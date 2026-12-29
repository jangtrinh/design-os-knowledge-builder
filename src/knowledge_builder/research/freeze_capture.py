"""Freeze one page and append the capture log line that attests it."""

import os

from knowledge_builder.containment import ContainmentError
from knowledge_builder.processors.prepared import freeze_prepared_source, needs_preparation
from knowledge_builder.processors.web_freeze import (
    STEM,
    FreezeError,
    _open_run_sources,
    _validate_url,
    freeze_web_source,
)
from knowledge_builder.research.call_budget import BudgetExhausted, CaptureError, call_with_budget
from knowledge_builder.research.run_driver import _contained_run


def freeze_and_record(args):
    """Return (relative path, sha256, chars). Refuse before any read when the budget is spent."""
    if not args.root or not args.run or not args.stem:
        raise FreezeError("--freeze needs --root, --run and --stem")
    _contained_run(args.root, args.run)
    if STEM.fullmatch(args.stem or "") is None:
        raise FreezeError("--stem must be kebab-case: lowercase letters, digits, hyphens")
    _validate_url(args.target)
    _require_initialized(args.root, args.run)
    from_file = getattr(args, "from_file", None)
    prepare = getattr(args, "prepare", None)
    mineru_tier = getattr(args, "mineru_tier", "standard")
    use_prepared = from_file is not None and needs_preparation(from_file, prepare=prepare)
    origin = "prepared" if use_prepared else ("from-file" if from_file is not None else "fetched")
    written = {}

    def produce():
        if use_prepared:
            rel, digest, chars, cmd = freeze_prepared_source(
                args.target,
                args.root,
                args.run,
                args.stem,
                from_file,
                preparer=prepare or "auto",
                mineru_tier=mineru_tier,
            )
            written["chars"] = chars
            written["command"] = cmd
            return rel, digest, None
        if from_file is not None:
            rel, digest, chars = freeze_web_source(
                args.target, args.root, args.run, args.stem, from_file=from_file
            )
        else:
            rel, digest, chars = freeze_web_source(args.target, args.root, args.run, args.stem)
        written["chars"] = chars
        return rel, digest, None

    command = (lambda: written.get("command")) if use_prepared else None
    try:
        rel, digest, _exit = call_with_budget(
            args.root, args.run, produce, origin=origin, url=args.target, command=command
        )
    except BudgetExhausted:
        raise
    except CaptureError as exc:
        raise FreezeError(str(exc)) from exc
    return rel, digest, written["chars"]


def _require_initialized(root, run_id):
    """Open the run directory so a missing run fails before the budget check."""
    run_fd, extra = _open_run_sources(root, run_id)
    for descriptor in [run_fd, *extra]:
        if descriptor is not None:
            os.close(descriptor)


def freeze_error(exc):
    """True for the failures cmd_freeze already reports with a [-] prefix."""
    return isinstance(exc, (FreezeError, ContainmentError, CaptureError))
