"""
Logging facade for SubXPAT.

Every message the system emits goes through the `log` singleton, which writes to three sinks:

- the run log file (`output/<run_id>/run.log`): everything, INFO by default, DEBUG and below when
  `--debug` is given;
- the terminal, for warnings and errors only, prefixed and coloured when the stream supports it;
- the terminal, for the results and for the live progress line of the feature being run.

The live line is repainted in place (carriage return plus cursor movement) when the stream is a
terminal. When it is not (a redirected file, a pipe, a `nohup` log) nothing can be rewritten, so
every change is appended as its own line and the timer is never re-rendered on its own: only the
changes reach the destination.

Times are the cpu time of the process and of the waited children, the same counter behind every
`*_time` column of `run_stats.csv`, so the numbers printed here are the ones in the stats.

:author: Marco Biasion (project conventions), implemented for issue #187
"""

import logging
import os
import shutil
import sys
import threading
import time
from typing import IO, Any, Final, Literal, Sequence

from sxpat.utils.timer import Timer2

__all__ = [
    'Logger',
    'log',
    'supports_color',
]

_LOGGER_NAME: Final[str] = 'sxpat'
_LOG_FORMAT: Final[str] = '%(asctime)s.%(msecs)03d %(levelname)-7s %(name)s %(message)s'
_LOG_DATEFORMAT: Final[str] = '%H:%M:%S'

_ESCAPE: Final[str] = '\x1b['
_RESET: Final[str] = f'{_ESCAPE}0m'
_DIM: Final[str] = f'{_ESCAPE}2m'
_ERASE_DOWN: Final[str] = f'{_ESCAPE}0J'
_PREFIX_COLOR: Final[dict[int, str]] = {
    logging.WARNING: f'{_ESCAPE}33m',
    logging.ERROR: f'{_ESCAPE}31m',
    logging.CRITICAL: f'{_ESCAPE}31m',
}
_PREFIX_LABEL: Final[dict[int, str]] = {
    logging.WARNING: 'WARNING',
    logging.ERROR: 'ERROR',
    logging.CRITICAL: 'CRITICAL',
}

_REFRESH_INTERVAL: Final[float] = 1.0
_TICK_INTERVAL: Final[float] = 0.1
_NAME_WIDTH: Final[int] = 22
_FALLBACK_COLUMNS: Final[int] = 80


def _is_terminal(stream: IO[str]) -> bool:
    """Whether `stream` is a terminal, i.e. whether a line on it can be rewritten."""

    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def supports_color(stream: IO[str]) -> bool:
    """
    Approximate whether `stream` renders ANSI escape codes, following Django's `supports_color`.

    A redirected stream never does; `NO_COLOR`/`FORCE_COLOR` override; on Windows the console needs
    one of the hosts that handle virtual terminal codes.
    """

    if os.environ.get('NO_COLOR'): return False
    if os.environ.get('FORCE_COLOR'): return True
    if os.environ.get('TERM') == 'dumb': return False
    if not _is_terminal(stream): return False
    if sys.platform == 'win32':
        return (
            'ANSICON' in os.environ
            or 'WT_SESSION' in os.environ
            or os.environ.get('TERM_PROGRAM') == 'vscode'
        )
    return True


def _terminal_columns() -> int:
    try:
        return shutil.get_terminal_size(fallback=(_FALLBACK_COLUMNS, 24)).columns
    except OSError:
        return _FALLBACK_COLUMNS


def _format_seconds(seconds: float) -> str:
    return f'{seconds:.2f}s'


class _DebugLevelFilter(logging.Filter):
    """
    Drops the debug records above the debug level the run was asked for.

    `logging` has a single DEBUG level, while `--debug=N` selects how deep to go: a record emitted
    with `log.debug(message, level=k)` reaches the file only when the run was started with
    `--debug >= k`.
    """

    def __init__(self, logger: 'Logger') -> None:
        super().__init__()
        self._logger = logger

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno != logging.DEBUG: return True
        level: Any = getattr(record, 'debug_level', 1)
        return isinstance(level, int) and level <= self._logger.debug_level


class _TerminalHandler(logging.Handler):
    """Sends the warnings and errors to the terminal, through the façade (block-aware)."""

    def __init__(self, logger: 'Logger') -> None:
        super().__init__(level=logging.WARNING)
        self._logger = logger

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._logger._emit_terminal(record.levelno, record.getMessage())
        except Exception:
            self.handleError(record)


class Phase:
    """One phase of a step (e.g. the build and the solve of a subgraph extraction)."""

    def __init__(self, step: 'Step', name: str, *, summarise: bool) -> None:
        self._step = step
        self._name = name
        self._summarise = summarise

    def __enter__(self) -> 'Phase':
        self._step._enter_phase(self._name, summarise=self._summarise)
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: Any) -> Literal[False]:
        self._step._exit_phase()
        return False


class Step:
    """
    One main feature of the run: it owns the live line, its timer and its summary line.

    Entering the step paints the live line; each change of phase repaints it (or, when the terminal
    cannot be rewritten, appends one line); leaving the step prints a summary line that stays.
    """

    def __init__(self, log: 'Logger', name: str) -> None:
        self._log = log
        self._name = name
        self._timer = Timer2.default()
        self._phase: str | None = None
        self._phase_timer: Timer2 | None = None
        self._phase_summarise: bool = False
        self._phases: list[tuple[str, float]] = []
        self._detail: str = ''
        self._done: str = ''

    @property
    def name(self) -> str:
        return self._name

    @property
    def elapsed(self) -> float:
        total = self._timer.total()
        return float(total) if total is not None else 0.0

    @property
    def phase_elapsed(self) -> float:
        if self._phase_timer is None: return 0.0
        total = self._phase_timer.total()
        return float(total) if total is not None else 0.0

    def __enter__(self) -> 'Step':
        self._timer.start()
        self._log._begin_step(self)
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: Any) -> Literal[False]:
        try:
            self._timer.stop()
        except RuntimeError:
            pass
        self._log._end_step(self, failed=exc_type is not None, interrupted=isinstance(exc, KeyboardInterrupt))
        return False

    def phase(self, name: str, *, summarise: bool = True) -> Phase:
        """Open a phase: the live line shows its timer, `summarise` keeps it for the summary."""

        return Phase(self, name, summarise=summarise)

    def detail(self, text: str) -> None:
        """Set the text the live line shows, after the timers (never appended on its own)."""

        self._detail = text
        self._log._change_event(self, line=None)

    def done(self, text: str) -> None:
        """Set the text the summary line shows, after the total time."""

        self._done = text

    def _enter_phase(self, name: str, *, summarise: bool) -> None:
        self._phase = name
        self._phase_summarise = summarise
        self._phase_timer = Timer2.default().start()
        self._log._change_event(self, line=None)

    def _exit_phase(self) -> None:
        if self._phase is None or self._phase_timer is None: return
        elapsed = self._phase_timer.stop()
        seconds = float(elapsed) if elapsed is not None else 0.0
        name = self._phase
        if self._phase_summarise: self._phases.append((name, seconds))
        self._phase = None
        self._phase_timer = None
        self._phase_summarise = False
        # a completed phase is the unit of progress that is always reported
        line = f'{self._name}  {name} {_format_seconds(seconds)}'
        self._log._phase_done(self, line)

    def render(self) -> list[str]:
        """The live line, as the terminal should show it right now."""

        parts: list[str] = []
        if self._phase is not None:
            parts.append(self._phase)
            parts.append(_format_seconds(self.phase_elapsed))
            parts.append(f'(total {_format_seconds(self.elapsed)})')
        else:
            parts.append(_format_seconds(self.elapsed))
        if self._detail: parts.append(self._detail)
        return [self._fit(f'{self._name:<{_NAME_WIDTH}}  {"  ".join(parts)}')]

    def summary(self) -> str:
        """The line that stays once the step is over."""

        parts: list[str] = [_format_seconds(self.elapsed)]
        phases = self._phases_summary()
        if phases: parts.append(f'({phases})')
        if self._done: parts.append(self._done)
        return self._fit(f'{self._name:<{_NAME_WIDTH}}  {"  ".join(parts)}')

    def _phases_summary(self) -> str:
        totals: dict[str, float] = {}
        for name, seconds in self._phases:
            totals[name] = totals.get(name, 0.0) + seconds
        return ', '.join(f'{name} {_format_seconds(seconds)}' for name, seconds in totals.items())

    def _fit(self, line: str) -> str:
        columns = self._log.columns
        return line if len(line) < columns else line[:columns - 1]


class _NullPhase:
    """The phase used when no step is open, e.g. when an extraction runs outside a step."""

    def __enter__(self) -> '_NullPhase': return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: Any) -> Literal[False]:
        return False


class Logger:
    """Single entry point for every message SubXPAT emits."""

    def __init__(self) -> None:
        self._logger: logging.Logger = logging.getLogger(_LOGGER_NAME)
        self._logger.setLevel(logging.DEBUG)
        self._logger.propagate = False
        self._debug: int = 0
        self._stream: IO[str] = sys.stdout
        self._terminal: bool = False
        self._color: bool = False
        self._columns: int = _FALLBACK_COLUMNS
        self._lock: threading.RLock = threading.RLock()
        self._block: int = 0
        self._last_paint: float = 0.0
        self._step: Step | None = None
        self._context: str = ''
        self._ticker: threading.Thread | None = None
        self._stop: threading.Event = threading.Event()
        self._closed: bool = False

    # > configuration

    def configure(self, path: str, *, debug: int = 0, stream: IO[str] | None = None) -> 'Logger':
        """Open the run log at `path` and route the terminal diagnostics to `stream`."""

        with self._lock:
            if self._ticker is not None:
                self._stop.set()
                self._ticker.join(timeout=4 * _TICK_INTERVAL)
                self._ticker = None
            self._debug = max(0, int(debug))
            self._stream = stream if stream is not None else sys.stdout
            self._terminal = _is_terminal(self._stream)
            self._color = supports_color(self._stream)
            self._columns = _terminal_columns()
            self._closed = False

            for handler in tuple(self._logger.handlers): self._logger.removeHandler(handler)

            records = logging.FileHandler(path, mode='w', encoding='utf-8')
            records.setLevel(logging.DEBUG)
            records.setFormatter(logging.Formatter(_LOG_FORMAT, datefmt=_LOG_DATEFORMAT))
            records.addFilter(_DebugLevelFilter(self))
            self._logger.addHandler(records)
            self._logger.addHandler(_TerminalHandler(self))

            if self._terminal: self._start_ticker()
            return self

    def close(self, marker: str | None = None) -> None:
        """Stop repainting and, if a step is open, leave it on screen, marked when `marker` is set."""

        with self._lock:
            if self._closed: return
            self._closed = True
            self._stop.set()
            if self._step is not None:
                lines = self._step.render()
                suffix = '' if marker is None else f'  [{marker}]'
                if self._terminal and lines:
                    self._finish_block([lines[0] + suffix] if suffix else lines)
                elif lines and suffix:
                    self._write(lines[0] + suffix + '\n')
                self._step = None
            self._block = 0
            for handler in tuple(self._logger.handlers): handler.flush()

    @property
    def debug_level(self) -> int:
        return self._debug

    @property
    def columns(self) -> int:
        return self._columns

    @property
    def is_terminal(self) -> bool:
        return self._terminal

    # > records

    def set_context(self, **fields: str | int) -> None:
        """Prefix every following record with a short context, e.g. the iteration being run."""

        self._context = f'[{" ".join(f"{key}={value}" for key, value in fields.items())}] ' if fields else ''

    def clear_context(self) -> None:
        self._context = ''

    def debug(self, message: str, *, level: int = 1) -> None:
        self._logger.debug(self._context + message, extra={'debug_level': level})

    def info(self, message: str) -> None:
        self._logger.info(self._context + message)

    def warning(self, message: str) -> None:
        self._logger.warning(self._context + message)

    def error(self, message: str) -> None:
        self._logger.error(self._context + message)

    def exception(self, message: str) -> None:
        self._logger.exception(self._context + message)

    def result(self, text: str) -> None:
        """A result of the run: always on the terminal, and recorded in the log file."""

        self._logger.info(self._context + text)
        with self._lock:
            if self._closed: return
            self._write_line(text)

    # > progress

    def step(self, name: str) -> Step:
        """Open a main feature: live line while it runs, one summary line when it is over."""

        return Step(self, name)

    def progress(self, text: str) -> None:
        """Set the detail the live line shows for the open step (no-op when there is none)."""

        with self._lock:
            if self._step is not None: self._step.detail(text)

    def phase(self, name: str, *, summarise: bool = True) -> 'Phase | _NullPhase':
        """Open a phase on the step that is running, so that a mode can time its parts."""

        with self._lock:
            step = self._step
        if step is None: return _NullPhase()
        return step.phase(name, summarise=summarise)

    def _begin_step(self, step: Step) -> None:
        with self._lock:
            if self._step is not None:
                raise RuntimeError(f'A step ({self._step.name!r}) is already open.')
            self._step = step
            if self._terminal: self._paint(step.render())

    def _change_event(self, step: Step, line: str | None) -> None:
        with self._lock:
            if step is not self._step or self._closed: return
            if self._terminal: self._paint(step.render())
            elif line is not None: self._write(line + '\n')

    def _phase_done(self, step: Step, line: str) -> None:
        """A phase completed: recorded in the file, and a line of its own when nothing is rewritten."""

        self.info(line)
        self._change_event(step, line=line)

    def _end_step(self, step: Step, *, failed: bool, interrupted: bool) -> None:
        with self._lock:
            if step is not self._step or self._closed: return
            self._step = None
            if failed:
                marker = 'interrupted' if interrupted else 'failed'
                if self._terminal:
                    self._finish_block([f'{line}  [{marker}]' for line in step.render()])
                self.error(f'{step.name}: {marker} after {_format_seconds(step.elapsed)}')
                return
            summary = step.summary()
            self.info(summary)
            self._write_line(summary)

    # > terminal output

    def _emit_terminal(self, levelno: int, message: str) -> None:
        label = _PREFIX_LABEL.get(levelno, 'LOG')
        text = f'[{label}] {message}'
        color = _PREFIX_COLOR.get(levelno)
        if self._color and color is not None: text = f'{color}{text}{_RESET}'
        with self._lock:
            if self._closed: return
            self._write_line(text)

    def _write(self, text: str) -> None:
        try:
            self._stream.write(text)
            self._stream.flush()
        except (ValueError, OSError):
            pass

    def _write_line(self, text: str) -> None:
        """Write a permanent line, above the live block if there is one."""

        if self._terminal: self._erase_block()
        self._write(text + '\n')
        if self._terminal and self._step is not None: self._paint(self._step.render())

    def _erase_block(self) -> None:
        if not self._block: return
        self._write('\r')
        if self._block > 1: self._write(f'{_ESCAPE}{self._block - 1}A')
        self._write(_ERASE_DOWN)
        self._block = 0

    def _paint(self, lines: Sequence[str]) -> None:
        self._erase_block()
        if not lines: return
        styled = [f'{_DIM}{line}{_RESET}' for line in lines] if self._color else list(lines)
        self._write('\n'.join(styled))
        self._block = len(lines)
        self._last_paint = time.monotonic()

    def _finish_block(self, lines: Sequence[str]) -> None:
        """Leave the block on screen as permanent output and stop repainting it."""

        self._erase_block()
        if lines:
            styled = [f'{_DIM}{line}{_RESET}' for line in lines] if self._color else list(lines)
            self._write('\n'.join(styled) + '\n')
        self._block = 0

    def _start_ticker(self) -> None:
        if self._ticker is not None: return
        self._stop.clear()

        def tick() -> None:
            while not self._stop.wait(_TICK_INTERVAL):
                with self._lock:
                    if self._closed or self._step is None: continue
                    if time.monotonic() - self._last_paint < _REFRESH_INTERVAL: continue
                    self._paint(self._step.render())

        self._ticker = threading.Thread(target=tick, name='sxpat-log-ticker', daemon=True)
        self._ticker.start()


log: Final[Logger] = Logger()
"""The process-wide logger: import it, do not instantiate another one."""
