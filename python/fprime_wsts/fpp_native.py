"""The model of an F Prime project from FPP's Python bindings.

FPP 4 has no `fpp-to-json`: what it wrote is now read from the compiler itself, through the package
`fprime-fpp-python` (imported as `fpp`), which F Prime's requirements.txt pins beside `fprime-fpp`.
`fpp.analyze` of this package calls `analyze()` here when the FPP tools on PATH are of that kind. The
`Model` that comes out is the one `fpp.py` builds from the older tools' files.
"""

from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .fpp import (Component, Connection, Instance, Model, Numbered, Pattern, Port, PortDef, Topology, WstsError)

Position = Tuple[Path, int, int]


def bindings():
    """The `fpp` package, or a `WstsError` that says how to get it"""
    try:
        import fpp
        fpp.analyze, fpp.Symbol
    except (ImportError, AttributeError):
        raise WstsError(
            "The FPP tools on PATH have no fpp-to-json, and the Python package that replaces it, fprime-fpp-python, "
            "is not installed for the Python that runs fprime-wsts. Install the flight project's F Prime tools and "
            "fprime-wsts in one virtual environment (pip install -r <fprime>/requirements.txt), or add the package "
            "to this one (pip install fprime-fpp-python).") from None
    return fpp


def analyze(files: List[Path], base: Path) -> Model:
    """Analyse `files` together and build the model. Relative names are relative to `base`"""
    fpp = bindings()
    paths = [str(base / f) for f in files]
    try:
        analyzed = fpp.analyze(paths)
    except OSError as error:
        raise WstsError(f"the FPP model cannot be read: {error}") from None
    if analyzed.has_errors:
        errors = [str(d).rstrip() for d in analyzed.diagnostics if d.level == fpp.DiagnosticLevel.Error]
        raise WstsError("FPP analysis failed:\n" + "\n".join(errors))
    return _Reader(fpp, analyzed).model(files)


class _Reader:
    def __init__(self, fpp, analyzed):
        self.fpp = fpp
        self.ast = fpp.ast
        self.units = analyzed.ast
        self.analysis = analyzed.analysis
        self.paths: Dict[str, Path] = {}  # one Path per file: a model names each file thousands of times

    # -- Pieces -------------------------------------------------------

    def position(self, place) -> Position:
        """File, line and column of a `Loc` or a `Span`, counted from 1"""
        loc = place.resolve() if hasattr(place, "resolve") else place
        if loc.uri not in self.paths:
            self.paths[loc.uri] = Path(loc.uri)
        return self.paths[loc.uri], loc.line + 1, loc.column + 1

    def name(self, ident) -> str:
        """Dotted text of a qualified identifier, as written"""
        if isinstance(ident, self.ast.Qualified):
            return f"{self.name(ident.qualifier)}.{ident.name.data}"
        return ident.name.data

    def type_text(self, type_name) -> Optional[str]:
        """A type name as text: `U32`, `F64`, `bool`, `string`, or a qualified name as written"""
        if type_name is None:
            return None
        kind, kinds = type_name.kind, self.ast.TypeNameKind
        if isinstance(kind, (kinds.Integer, kinds.Floating)):
            return kind.value.name
        if isinstance(kind, kinds.Bool):
            return "bool"
        if isinstance(kind, kinds.String):
            return "string"
        return self.name(kind.value)

    def expr_text(self, expr) -> Optional[str]:
        """Dotted name of an expression that is a plain (possibly qualified) identifier"""
        if expr is None:
            return None
        kind, kinds = expr.kind, self.ast.ExprKind
        if isinstance(kind, kinds.Ident):
            return kind.value
        if isinstance(kind, kinds.Dot):
            left = self.expr_text(kind.e)
            return f"{left}.{kind.id.data}" if left else None
        return None

    def port(self, name: str, port) -> Port:
        if not isinstance(port, self.fpp.PortInstance.General):
            special = port.special_kind.name if isinstance(port, self.fpp.PortInstance.Special) else None
            return Port(name, "Special", None, special=special)
        port_type = None
        if isinstance(port.ty, self.fpp.PortInstanceType.DefPort):
            port_type = self.analysis.symbol_map[port.ty.definition.node_id].qualified_name
        return Port(name, type(port.kind).__name__, port_type, port.size, self.expr_text(port.node.size))

    def end(self, endpoint) -> Tuple[Optional[str], str]:
        """The component instance and the port at an end of a connection"""
        return self.port_of(endpoint.port)

    def port_of(self, identifier) -> Tuple[Optional[str], str]:
        instance = identifier.interface_instance.component_instance_opt
        port = identifier.port_instance
        while isinstance(port, self.fpp.PortInstance.Topology):
            port = port.underlying_port
        return instance.qualified_name if instance is not None else None, port.unqualified_name

    # -- The model ----------------------------------------------------

    def definitions(self, members: Iterable):
        """Every definition of a list of members, those in modules and in expanded templates too"""
        for member in members or ():
            yield member
            if isinstance(member, (self.ast.DefModule, self.ast.SpecTemplateExpand)):
                yield from self.definitions(member.members)

    def model(self, files: List[Path]) -> Model:
        port_defs: Dict[str, PortDef] = {}
        for unit in self.units:
            for node in self.definitions(unit.members):
                if isinstance(node, self.ast.DefPort):
                    name = self.analysis.symbol_map[node.node_id].qualified_name
                    port_defs[name] = PortDef(
                        name,
                        [(p.name, self.type_text(p.type_name) or "?", p.kind == self.ast.FormalParamKind.Ref)
                         for p in node.params],
                        self.type_text(node.return_type))
        components = {s.qualified_name: self.component(s.qualified_name, c)
                      for s, c in self.analysis.component_map.items()}
        instances = {s.qualified_name: self.instance(s.qualified_name, i)
                     for s, i in self.analysis.component_instance_map.items()}
        topologies = {s.qualified_name: self.topology(s.qualified_name, t)
                      for s, t in self.analysis.topology_map.items()}
        return Model(components, instances, topologies, files, port_defs)

    def component(self, name: str, component) -> Component:
        return Component(
            name, component.node.kind.name.lower(), *self.position(component.node.location),
            ports={n: self.port(n, p) for n, p in component.port_map.items()},
            # A parameter brings two commands that carry its own name: as the older tools' files have it
            commands=sorted(c.node.name for c in component.command_map.values()),
            events=sorted(e.name for e in component.event_map.values()),
            channels=sorted(c.name for c in component.tlm_channel_map.values()),
            params=sorted(p.name for p in component.param_map.values()))

    def instance(self, name: str, instance) -> Instance:
        node = instance.node
        file, line, col = self.position(node.location)
        _, type_line, type_col = self.position(node.component.location)
        return Instance(
            name=name, component=instance.component_symbol.qualified_name, base_id=instance.base_id,
            max_id=instance.max_id, file=file, line=line, col=col, type_line=type_line, type_col=type_col,
            type_text=self.name(node.component), has_queue=instance.queue_size is not None,
            has_phases=bool(node.init_specs))

    def topology(self, name: str, analyzed) -> Topology:
        node = analyzed.node
        topology = Topology(name, *self.position(node.location), deployment=node.is_deployment)
        # In the order of the places they are named at, as FPP 3 has them: the generated files follow it
        named = {i.qualified_name: self.position(span) for i, span in analyzed.component_instance_map.items()}
        topology.instances = sorted(named, key=lambda i: (str(named[i][0]), *named[i][1:]))
        for graph, connections in analyzed.connection_map.items():
            for connection in connections:
                source, target = connection.from_, connection.to
                ends = (*self.end(source), *self.end(target))
                if ends[0] and ends[2]:
                    topology.connections.append(Connection(
                        graph, *ends, self.position(source.loc), self.position(target.loc),
                        source.topology_port is not None, target.topology_port is not None,
                        source.port_number, target.port_number))
        # The connections of the two tables are objects of their own, equal only to themselves: they are
        # matched by their ends and where these are written
        numbers: Dict[tuple, List[int]] = {}
        for index, table in enumerate((analyzed.from_port_number_map, analyzed.to_port_number_map)):
            for connection, number in table.items():
                key = tuple((self.end(e), e.loc, e.port_number) for e in (connection.from_, connection.to))
                numbers.setdefault(key, [-1, -1])[index] = number
        for ((from_end, *_), (to_end, *_)), (from_index, to_index) in numbers.items():
            if from_end[0] and to_end[0]:
                topology.numbered.append(Numbered(*from_end, from_index, *to_end, to_index))
        for port_name, exported in analyzed.port_map.items():
            instance, port = self.port_of(exported.pii)
            if instance:
                topology.exported[port_name] = (instance, port)
                topology.exported_loc[port_name] = self.position(exported.node.location)
        for kind, pattern in analyzed.pattern_map.items():
            explicit = bool(pattern.node.targets)
            if explicit:
                topology.explicit_pattern_targets.append(kind.name)
            source = pattern.source[0].qualified_name
            if kind.name == "Time":
                topology.time_source = source
            _, source_line, source_col = self.position(pattern.node.source.location)
            topology.patterns.append(Pattern(
                kind.name, source, *self.position(pattern.node.location), source_line, source_col, explicit))
        topology.packet_sets = [self.position(m.location) for m in node.members
                                if isinstance(m, self.ast.SpecTlmPacketSet)]
        return topology
