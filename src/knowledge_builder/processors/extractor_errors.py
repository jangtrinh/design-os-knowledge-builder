"""One line for a failed external extractor: not installed, or could not read this file."""


def extractor_error(program, package, source, exc):
    if isinstance(exc, FileNotFoundError):
        return RuntimeError(f"{program} is not installed: install {package}, then run the same command again")
    return RuntimeError(f"{program} could not read {source}: {_last_line(getattr(exc, 'stderr', None)) or exc}")


def _last_line(stderr):
    text = stderr.decode("utf-8", errors="replace") if isinstance(stderr, bytes) else stderr or ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""
