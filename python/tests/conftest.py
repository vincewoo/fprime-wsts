"""Set-up of the whole Python suite: the answers of the FPP tools are kept (`fpp_cache.py`)"""

import fpp_cache
import pytest


def pytest_configure(config):
    config._fpp_cache = fpp_cache.install()
    if config._fpp_cache and not hasattr(config, "workerinput"):
        config._fpp_cache.prune()


def pytest_sessionfinish(session):
    cache = getattr(session.config, "_fpp_cache", None)
    if cache and hasattr(session.config, "workeroutput"):
        session.config.workeroutput["fpp_cache"] = (cache.hits, cache.misses)


@pytest.hookimpl(optionalhook=True)  # pytest-xdist may not be there
def pytest_testnodedown(node, error):
    """A worker of pytest-xdist is done: its counts, for the summary"""
    hits, misses = getattr(node, "workeroutput", {}).get("fpp_cache", (0, 0))
    cache = getattr(node.config, "_fpp_cache", None)
    if cache:
        cache.hits += hits
        cache.misses += misses


def pytest_terminal_summary(terminalreporter, config):
    cache = getattr(config, "_fpp_cache", None)
    if cache and cache.hits + cache.misses:
        terminalreporter.write_line(
            f"FPP tools: {cache.misses} runs, {cache.hits} answers reused ({cache.directory})")
