"""`fprime-wsts scaffold`: start a surrogate that mirrors a flight component.

A mirror surrogate has exactly the ports, commands, events, telemetry and parameters of
the component it replaces, with the same identifiers. Substituting it leaves the
deployment's dictionary identical to flight, which the general-purpose surrogates cannot
do for drivers that have dictionary entries of their own.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import List, Optional

import yaml

from . import fpp, scaffold_cpp
from .fpp import WstsError
from .generate import _mask, _matching_brace, _offset
from .manifest import TOOLKIT_ROOT, load_manifest
from .newmodel import add_to_list, find_manifest

README = """# {new_base}: simulation surrogate for {original}

Created by `fprime-wsts scaffold`, as a driver of kind `{kind}`. The model in `{new_base}.fpp` is a copy of
`{original}`: same ports, same dictionary entries, same identifiers. Keep it that way
and a deployment that substitutes it keeps a flight-identical dictionary.

`{new_base}.hpp` and `.cpp` are yours to change. The scaffold read what each port is for from its name and its
types, and the public methods from the flight class. Check it against the flight driver:

- the outcome of a transfer: which status, on which port, and when (from the main loop, or at once)
- events and telemetry: they are in the model, and nothing emits them yet
- what `configure()` and the like take is accepted and not looked at

{todo}
{use}
A guess of the wrong kind of driver is corrected with `--kind` ({kinds}). For a register interface component
(register read and write ports, an interrupt output) derive from `Wsts::RegisterSurrogate`, which has the bus
side of every handler (`Wsts/Core/RegisterSurrogate.hpp`; docs/surrogate-guide.md, "A register block").
"""

USE_BY_HAND = """To use it, add this directory to the simulation project's build (`add_fprime_subdirectory()` in its
`library.cmake`) and name `wsts-catalog.yaml` under `catalogs:` in the deployment manifest. From then on
`{original}` instances are replaced by `{new_name}`.
"""

USE = """The manifest names it through the catalog `{catalog}`: `{original}` instances are replaced by `{new_name}`.
"""

DIRECTORY = "Surrogates"
CATALOG = f"{DIRECTORY}/wsts-catalog.yaml"

LIBRARY_CMAKE = """\
####
# library.cmake: the modules of this simulation project (written by fprime-wsts scaffold).
# The generated simulated deployment lists this project under library_locations, so F Prime
# includes this file.
####
"""

#: What the catalog says of an endpoint whose surrogate has ports of its own
ENDPOINT_FLAGS = {"i2c": "i2c_endpoint", "spi": "spi_endpoint", "bytestream": "bytestream_endpoint", "gpio": "gpio_endpoint"}


def catalog_entry(new_name: str, original: str, kind: str, bind: bool = True) -> str:
    lines = [f"  - surrogate: {new_name}", "    replaces:", f"      - {original}"]
    if kind in ENDPOINT_FLAGS:
        lines.append(f"    {ENDPOINT_FLAGS[kind]}: true   # what its bus endpoint carries: its ports have names of their own")
    if not bind:
        lines.append("    endpoint: none   # a tick source: nothing goes over the simulated bus")
    return "\n".join(lines) + "\n"


def simulation_project(path: Path) -> Optional[Path]:
    """The manifest of a simulation project, when `path` is one and has a single deployment"""
    return find_manifest(path) if not (path / "settings.ini").is_file() else None


def implementation_template(work: Path, model_file: Path, base: str, dependencies: List[Path]) -> str:
    """The handlers that a component has to have, as the FPP tools write them"""
    out = work / "template"
    out.mkdir(exist_ok=True)
    imports = ["-i", ",".join(str(d) for d in dependencies)] if dependencies else []
    fpp._run("fpp-to-cpp", ["-t", "-d", str(out), "-p", str(model_file.parent), *imports, str(model_file)], work)
    return next(out.glob(f"**/{base}.template.cpp")).read_text()


def flight_header(component: fpp.Component) -> Optional[Path]:
    """The header with the class of a flight component"""
    base = component.name.rpartition(".")[2]
    beside = component.file.parent
    named = [beside / f"{base}{suffix}" for suffix in (".hpp", ".h")]
    for path in [*named, *sorted(beside.glob("*.h*"))]:
        if path.is_file() and re.search(rf"\bclass\s+{re.escape(base)}\b[^;{{]*\{{", path.read_text(errors="replace")):
            return path
    return None


def _use_in_project(project: Path, manifest: Path, module: Path, entry: str) -> List[str]:
    """Build the new module with the simulation project, and name it in its catalog and manifest. What is left to do"""
    left = []
    relative = module.relative_to(project).as_posix()
    library = project / "library.cmake"
    line = f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{relative}")'
    text = library.read_text() if library.exists() else LIBRARY_CMAKE
    if line not in text:
        library.write_text(text + ("" if text.endswith("\n") else "\n") + line + "\n")
    catalog = project / CATALOG
    if catalog.exists() and not re.search(r"^surrogates:\s*$", catalog.read_text(), re.M):
        left.append(f"add to {catalog}, under surrogates:\n{entry}")
    elif not catalog.exists() or entry.splitlines()[0] not in catalog.read_text().splitlines():
        text = catalog.read_text() if catalog.exists() else "# Which components the surrogates of this project replace\nsurrogates:\n"
        catalog.write_text(text + ("" if text.endswith("\n") else "\n") + entry)
    written = manifest.read_text()
    if CATALOG not in [str(c) for c in (yaml.safe_load(written) or {}).get("catalogs") or []]:
        new = add_to_list(written, ["catalogs"], f"  - {CATALOG}", CATALOG)
        if new is None:
            left.append(f"add {CATALOG} to catalogs: in {manifest}")
        else:
            manifest.write_text(new)
    return left


def fpp_include_directory(output: Path) -> str:
    """The path that sources include a module's headers by: below the F Prime project or simulation project it is in"""
    for parent in output.parents:
        if (parent / "settings.ini").is_file() or (parent / "library.cmake").is_file() or find_manifest(parent) is not None:
            return output.relative_to(parent).as_posix()
    return output.name


def scaffold_cli(args) -> int:
    project_root = Path(args.project).resolve()
    # In a simulation project: its flight project's component, and a surrogate that the project builds and uses
    simulation, manifest = None, Path(args.manifest).resolve() if args.manifest else simulation_project(project_root)
    if manifest is not None:
        simulation = manifest.parent
        project_root = load_manifest(manifest).project_root()
    settings = fpp.read_settings(project_root)
    base = args.component.rpartition(".")[2]
    if args.output:
        output = Path(args.output).resolve()
    elif simulation is not None:
        output = simulation / DIRECTORY / (args.name.rpartition(".")[2] if args.name else f"Sim{base}")
    else:
        raise WstsError("--output is needed, unless --project is a simulation project with one deployment "
                        "manifest, or --manifest names one")
    if simulation is not None and simulation not in output.parents:
        raise WstsError(f"{output} is outside the simulation project {simulation}: leave out --output")
    if output.exists() and any(output.iterdir()):
        raise WstsError(f"{output} exists and is not empty")

    with tempfile.TemporaryDirectory(prefix="wsts-scaffold-") as scratch:
        work = Path(scratch)
        roots = [settings.framework_path, *settings.library_locations, settings.project_root, TOOLKIT_ROOT / "Wsts"]
        # As the generator reads the project: of the configuration files that are overridden
        # with CONFIGURATION_OVERRIDES only the winner is read
        found = fpp.find_fpp_files(roots)
        overrides, _ = fpp.find_config_overrides(
            [settings.framework_path, *settings.library_locations, TOOLKIT_ROOT / "Wsts", settings.project_root])
        overrides = [o for o in overrides if o.winner in found and any(r in found for r in o.replaced)]
        candidates = fpp.select_candidates(found, settings.framework_path, overrides)
        located = fpp.locate_defs(work, candidates)
        source = located.get(("component", args.component))
        if source is None and "." not in args.component:
            named = sorted(name for kind, name in located if kind == "component" and name.rpartition(".")[2] == args.component)
            if named:
                raise WstsError(f"give the component's full name: {' or '.join(named)}")
        if source is None:
            raise WstsError(f"component {args.component} was not found under the project, its libraries or the framework")
        model = fpp.analyze(work, fpp.depend(work, [source]) + [source])
        component = model.components[args.component]

        module, _, base = args.component.rpartition(".")
        new_name = args.name or ((module + "." if module else "") + "Sim" + base)
        new_module, _, new_base = new_name.rpartition(".")

        text = component.file.read_text()
        masked = _mask(text)
        start = _offset(text, component.line, component.col)
        opening = masked.find("{", start)
        closing = _matching_brace(masked, opening)
        header = text[start:opening]
        if not re.search(r"\bcomponent\s+" + re.escape(base) + r"\b", header):
            raise WstsError(f"{component.file}:{component.line}: could not locate the definition of {args.component}")
        header = re.sub(r"\bcomponent\s+" + re.escape(base) + r"\b", f"component {new_base}", header)
        body = text[opening:closing + 1]

        output.mkdir(parents=True, exist_ok=True)
        # Included model fragments (events, telemetry) are copied so the mirror stays self-contained
        for include in re.findall(r'^\s*include\s+"([^"]+)"', body, re.M):
            target = output / include
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text((component.file.parent / include).read_text())

        indent = "  " if new_module else ""
        lines = [f"# Simulation surrogate mirroring {args.component}. Created by `fprime-wsts scaffold`.", ""]
        if new_module:
            lines += [f"module {new_module} {{", ""]
        lines.append(f"{indent}@ Simulation surrogate for {args.component}: same ports and dictionary entries")
        # At the depth of its new module, whatever it was at in the old one
        copied = re.sub(rf"\n {{0,{component.col - 1}}}", "\n" + indent, header + body)
        lines.append(indent + re.sub(r"\n +(?=\n)", "\n", copied))
        if new_module:
            lines += ["", "}"]
        model_file = output / f"{new_base}.fpp"
        model_file.write_text("\n".join(lines) + "\n")

        (output / "CMakeLists.txt").write_text(
            "register_fprime_library(\n"
            "    AUTOCODER_INPUTS\n"
            f'        "${{CMAKE_CURRENT_LIST_DIR}}/{new_base}.fpp"\n'
            "    SOURCES\n"
            f'        "${{CMAKE_CURRENT_LIST_DIR}}/{new_base}.cpp"\n'
            "    HEADERS\n"
            f'        "${{CMAKE_CURRENT_LIST_DIR}}/{new_base}.hpp"\n'
            "    DEPENDS\n"
            "        Wsts_Core\n"
            ")\n"
        )
        try:
            dependencies = fpp.depend(work, [model_file])
            fpp.check(work, dependencies + [model_file])
        except WstsError as error:
            hint = ""
            if module and new_module != module:
                hint = (f"\nThe model was copied out of module {module}, so names it used relative to that "
                        f"module (for example `import Gpio` for `{module}.Gpio`) must be qualified. "
                        f"Edit {model_file} and run fpp-check again, or keep module {module} with --name.")
            raise WstsError(f"the scaffolded model {model_file} does not pass fpp-check:\n{error}{hint}") from None

        # ---- The implementation ----
        handlers = scaffold_cpp.read_handlers(implementation_template(work, model_file, new_base, dependencies))
        header = flight_header(component)
        api = scaffold_cpp.read_api(header, base) if header else scaffold_cpp.PublicApi()
        include_roots = [settings.project_root, settings.framework_path, *settings.library_locations]

        def found_header(name: str) -> bool:
            """A header the simulated build has: the C++ library's, or in a build root"""
            return bool(re.fullmatch(r"[a-z_]+|(std\w+|string|math|limits|assert)\.h", name)) or any(
                (root / name).is_file() for root in include_roots) or name.startswith("config/")

        # Without its own .hpp beside it a class includes by the path below its build root
        root = next((r for r in [simulation] if r is not None), None)
        below = output.relative_to(root).as_posix() if root is not None else fpp_include_directory(output)
        rendered = scaffold_cpp.Writer(
            args.component, new_name, None if args.kind in (None, "auto") else args.kind, component, model, located,
            handlers, api, below, found_header).render()
        (output / f"{new_base}.hpp").write_text(rendered.hpp)
        (output / f"{new_base}.cpp").write_text(rendered.cpp)

    entry = catalog_entry(new_name, args.component, rendered.kind, rendered.needs_bind)
    left: List[str] = []
    if simulation is not None:
        left = _use_in_project(simulation, manifest, output, entry)
    else:
        (output / "wsts-catalog.yaml").write_text("surrogates:\n" + entry)
    use = USE if simulation is not None else USE_BY_HAND
    (output / "README.md").write_text(README.format(
        new_base=new_base, original=args.component, kind=rendered.kind, kinds=", ".join(scaffold_cpp.KINDS),
        todo="".join(f"- TODO: {item}\n" for item in rendered.todo),
        use=use.format(original=args.component, new_name=new_name, catalog=CATALOG)))

    counts = (f"{len(component.ports)} ports, {len(component.commands)} commands, {len(component.events)} events, "
              f"{len(component.channels)} channels")
    print(f"Created {new_name} in {output}, mirroring {args.component} ({counts}).")
    guessed = "" if args.kind not in (None, "auto") else " (--kind says otherwise)"
    print(f"Written as a surrogate of kind '{rendered.kind}'{guessed}: {new_base}.hpp and {new_base}.cpp.")
    if simulation is not None and not left:
        print(f"{manifest.name} uses it through {CATALOG}. Next: fprime-wsts generate {manifest.name}")
    for item in [*rendered.todo, *left]:
        print(f"TODO: {item}")
    print(f"What to check is in {output / 'README.md'}.")
    return 0
