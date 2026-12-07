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
changes reach the destination. Nothing is ever truncated outside a terminal, since nothing wraps
there.

The live line counts wall time, so that a step waiting on a child process still shows the time
passing; everything that stays on screen (a summary line, the per-phase lines of a redirected run)
reports the cpu time of the process and of the waited children, the counter behind the `*_time`
columns of `run_stats.csv`. A step's total spans the whole step, so for the steps whose column
measures only their core (the error evaluation of the verification) the printed number is larger.

Concurrency: one reentrant lock guards the stream, the painted block and the open step; no record is
emitted while that lock is held, so the only lock order is logging's handler lock first, this one
second. This class is the only writer to the stream, and the ticker that repaints the timer is the
only other thread.

:author: Lorenzo Spada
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
}
_PREFIX_LABEL: Final[dict[int, str]] = {
    logging.WARNING: 'WARNING',
    logging.ERROR: 'ERROR',
}

_REFRESH_INTERVAL: Final[float] = 1.0
_TICK_INTERVAL: Final[float] = 0.1
_TICKER_JOIN_TIMEOUT: Final[float] = 1.0
_NAME_WIDTH: Final[int] = 22
_FALLBACK_COLUMNS: Final[int] = 80
_MIN_COLUMNS: Final[int] = 20


def _is_terminal(stream: IO[str]) -> bool:
    """Whether `stream` is a terminal, i.e. whether a line on it can be rewritten."""

    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def supports_color(stream: IO[str]) -> bool:
    """
    Approximate whether `stream` renders ANSI escape codes, following Django's `supports_color`.

    Only a terminal does: a redirected stream never gets colours, and `NO_COLOR`/`TERM=dumb` turn
    them off.
    """

    if os.environ.get('NO_COLOR'): return False
    if os.environ.get('TERM') == 'dumb': return False
    return _is_terminal(stream)


def _stream_columns(stream: IO[str]) -> int:
    """
    The width of the terminal behind `stream`, re-read so that a resize is followed.

    A pty that is not attached to a real window reports a width of zero or one column; such a size
    would truncate every painted line to a character, so it is discarded in favour of the usual
    fallback.
    """

    columns = 0
    try:
        columns = os.get_terminal_size(stream.fileno()).columns
    except (AttributeError, ValueError, OSError):
        columns = 0
    if columns < _MIN_COLUMNS:
        try:
            columns = shutil.get_terminal_size(fallback=(_FALLBACK_COLUMNS, 24)).columns
        except OSError:
            columns = _FALLBACK_COLUMNS
    return columns if columns >= _MIN_COLUMNS else _FALLBACK_COLUMNS


def _format_seconds(seconds: float) -> str:
    return f'{seconds:.2f}s'


def _fit(text: str, columns: int) -> str:
    """Keep a painted line inside the terminal width, since a wrapped line cannot be erased."""

    return text if len(text) < columns else text[:max(columns - 1, 1)]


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
    """Sends the warnings and errors to the terminal, through the facade (block-aware)."""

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
        # two clocks: the cpu counter (the one of the `*_time` columns) for the summaries, and the
        # wall clock for the live line, so that a step waiting on a child still shows time passing
        self._timer = Timer2.default()
        self._wall_start: float = time.perf_counter()
        self._wall_total: float | None = None
        self._phase_wall_start: float | None = None
        self._phase_wall: float = 0.0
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
    def elapsed_wall(self) -> float:
        """Wall time since the step opened (frozen once it is over): what the live line shows."""

        if self._wall_total is not None: return self._wall_total
        return time.perf_counter() - self._wall_start

    @property
    def phase_elapsed_wall(self) -> float:
        """Wall time of the phase in progress (frozen once it is over)."""

        if self._phase_wall_start is None: return self._phase_wall
        return time.perf_counter() - self._phase_wall_start

    def __enter__(self) -> 'Step':
        self._timer.start()
        self._wall_start = time.perf_counter()
        self._log._begin_step(self)
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: Any) -> Literal[False]:
        try:
            self._timer.stop()
        except RuntimeError:
            pass
        self._wall_total = time.perf_counter() - self._wall_start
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
        if self._phase is not None:
            raise RuntimeError(f'Phase {self._phase!r} of step {self._name!r} is still open.')
        self._phase = name
        self._phase_summarise = summarise
        self._phase_timer = Timer2.default().start()
        self._phase_wall_start = time.perf_counter()
        self._log._change_event(self, line=None)

    def _exit_phase(self) -> None:
        if self._phase is None or self._phase_timer is None: return
        elapsed = self._phase_timer.stop()
        seconds = float(elapsed) if elapsed is not None else 0.0
        name = self._phase
        summarise = self._phase_summarise
        if summarise: self._phases.append((name, seconds))
        self._phase = None
        self._phase_timer = None
        self._phase_wall_start = None
        self._phase_summarise = False
        # a completed phase is the unit of progress that is always reported
        self._log._phase_done(self, f'{self._name}  {name} {_format_seconds(seconds)}', recorded=summarise)

    def render(self) -> list[str]:
        """The live line, as the terminal should show it right now (untruncated)."""

        parts: list[str] = []
        if self._phase is not None:
            parts.append(self._phase)
            parts.append(_format_seconds(self.phase_elapsed_wall))
            parts.append(f'(total {_format_seconds(self.elapsed_wall)})')
        else:
            parts.append(_format_seconds(self.elapsed_wall))
        if self._detail: parts.append(self._detail)
        return [f'{self._name:<{_NAME_WIDTH}}  {"  ".join(parts)}']

    def summary(self) -> str:
        """The line that stays once the step is over (untruncated)."""

        parts: list[str] = [_format_seconds(self.elapsed)]
        phases = self._phases_summary()
        if phases: parts.append(f'({phases})')
        if self._done: parts.append(self._done)
        return f'{self._name:<{_NAME_WIDTH}}  {"  ".join(parts)}'

    def _phases_summary(self) -> str:
        totals: dict[str, float] = {}
        for name, seconds in self._phases:
            totals[name] = totals.get(name, 0.0) + seconds
        return ', '.join(f'{name} {_format_seconds(seconds)}' for name, seconds in totals.items())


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
        self._lock: threading.RLock = threading.RLock()
        self._block: int = 0
        self._last_paint: float = 0.0
        self._step: Step | None = None
        self._context: str = ''
        self._paused: bool = False
        self._ticker: threading.Thread | None = None
        self._stop: threading.Event = threading.Event()
        self._closed: bool = False

    # > configuration

    def configure(self, path: str, *, debug: int = 0, stream: IO[str] | None = None) -> 'Logger':
        """Open the run log at `path` and route the terminal diagnostics to `stream`."""

        self._stop_ticker()
        with self._lock:
            for handler in tuple(self._logger.handlers):
                self._logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass

            self._debug = max(0, int(debug))
            self._stream = stream if stream is not None else sys.stdout
            self._terminal = _is_terminal(self._stream)
            self._color = supports_color(self._stream)
            self._block = 0
            self._paused = False
            self._closed = False

            records = logging.FileHandler(path, mode='w', encoding='utf-8')
            records.setLevel(logging.DEBUG)
            records.setFormatter(logging.Formatter(_LOG_FORMAT, datefmt=_LOG_DATEFORMAT))
            records.addFilter(_DebugLevelFilter(self))
            self._logger.addHandler(records)
            self._logger.addHandler(_TerminalHandler(self))

        if self._terminal: self._start_ticker()
        return self

    def close(self, marker: str | None = None) -> None:
        """
        Stop repainting and, if a step is still open, leave it on screen and record it, marked when
        `marker` is set. Idempotent.
        """

        self._stop_ticker()
        open_step = self._step
        if open_step is not None:
            state = 'stopped' if marker is None else marker
            text = f'{open_step.name}: {state} after {_format_seconds(open_step.elapsed)}'
            if marker is None: self.info(text)
            else: self.error(text)

        with self._lock:
            if self._closed: return
            self._closed = True
            step, self._step = self._step, None
            if step is not None:
                line = step.render()[0]
                if marker: line = f'{line}  [{marker}]'
                if self._terminal: self._finish_block([_fit(line, _stream_columns(self._stream))])
                else: self._write(line + '\n')
            self._block = 0
            for handler in tuple(self._logger.handlers):
                try:
                    handler.flush()
                except Exception:
                    pass

    @property
    def debug_level(self) -> int:
        return self._debug

    # > records

    def set_context(self, **fields: str | int) -> None:
        """Prefix every following record with a short context, e.g. the iteration being run."""

        self._context = f'[{" ".join(f"{key}={value}" for key, value in fields.items())}] ' if fields else ''

    def debug(self, message: str, *args: object, level: int = 1) -> None:
        """A record for the log file only, written when the run was started with `--debug >= level`.

        Pass the values as `%s` arguments rather than formatting them in the caller, so that a run
        without `--debug` does not pay for building the message.
        """

        self._logger.debug(self._context + message, *args, extra={'debug_level': level})

    def info(self, message: str, *args: object) -> None:
        self._logger.info(self._context + message, *args)

    def warning(self, message: str, *args: object) -> None:
        self._logger.warning(self._context + message, *args)

    def error(self, message: str, *args: object) -> None:
        self._logger.error(self._context + message, *args)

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
            step = self._step
            if step is None: return
            step._detail = text
        self._change_event(step, line=None)

    def phase(self, name: str, *, summarise: bool = True) -> 'Phase | _NullPhase':
        """Open a phase on the step that is running, so that a mode can time its parts."""

        with self._lock:
            step = self._step
        if step is None: return _NullPhase()
        return step.phase(name, summarise=summarise)

    def pause(self) -> None:
        """Erase the live line so that something else can own the terminal (e.g. `input()`)."""

        with self._lock:
            self._paused = True
            if self._terminal: self._erase_block()

    def resume(self) -> None:
        """Repaint the live line after `pause()`."""

        with self._lock:
            self._paused = False
            if self._terminal and self._step is not None: self._paint_step(self._step)

    def _begin_step(self, step: Step) -> None:
        with self._lock:
            if self._step is not None:
                raise RuntimeError(f'A step ({self._step.name!r}) is already open.')
            if self._terminal: self._paint_step(step)
            self._step = step

    def _change_event(self, step: Step | None, line: str | None) -> None:
        with self._lock:
            if step is None or step is not self._step or self._closed or self._paused: return
            if self._terminal: self._paint_step(step)
            elif line is not None: self._write(line + '\n')

    def _phase_done(self, step: Step, line: str, *, recorded: bool) -> None:
        """A phase completed: a line of its own when nothing is rewritten, a record when it counts."""

        with self._lock:
            current = step is self._step and not self._closed
        if not current: return
        if recorded: self.info(line)
        self._change_event(step, line=line)

    def _end_step(self, step: Step, *, failed: bool, interrupted: bool) -> None:
        with self._lock:
            if step is not self._step or self._closed: return
            self._step = None
            if failed:
                if self._terminal:
                    marker = 'interrupted' if interrupted else 'failed'
                    columns = _stream_columns(self._stream)
                    self._finish_block([_fit(f'{line}  [{marker}]', columns) for line in step.render()])
            else:
                self._write_line(step.summary())

        # outside the lock: emitting a record takes logging's handler lock
        if failed:
            marker = 'interrupted' if interrupted else 'failed'
            self.error(f'{step.name}: {marker} after {_format_seconds(step.elapsed)}')
        else:
            self.info(step.summary())

    # > terminal output

    def _emit_terminal(self, levelno: int, message: str) -> None:
        label = _PREFIX_LABEL.get(levelno, 'LOG')
        text = f'[{label}] {message}'
        color = _PREFIX_COLOR.get(levelno)
        if self._color and color is not None: text = f'{color}{text}{_RESET}'
        with self._lock:
            if self._closed: return
            self._write_line(text)

    def _write(self, text: str) -> bool:
        try:
            self._stream.write(text)
            self._stream.flush()
            return True
        except Exception:
            return False

    def _write_line(self, text: str) -> None:
        """Write a permanent line, above the live block if there is one."""

        if self._terminal: self._erase_block()
        self._write(text + '\n')
        if self._terminal and self._step is not None and not self._paused: self._paint_step(self._step)

    def _erase_block(self) -> None:
        if not self._block: return
        self._write('\r')
        if self._block > 1: self._write(f'{_ESCAPE}{self._block - 1}A')
        self._write(_ERASE_DOWN)
        self._block = 0

    def _paint_step(self, step: Step) -> None:
        columns = _stream_columns(self._stream)
        self._paint([_fit(line, columns) for line in step.render()])

    def _paint(self, lines: Sequence[str]) -> None:
        self._erase_block()
        if not lines: return
        styled = [f'{_DIM}{line}{_RESET}' for line in lines] if self._color else list(lines)
        self._block = len(lines) if self._write('\n'.join(styled)) else 0
        self._last_paint = time.monotonic()

    def _finish_block(self, lines: Sequence[str]) -> None:
        """Leave the block on screen as permanent output and stop repainting it."""

        self._erase_block()
        if lines:
            styled = [f'{_DIM}{line}{_RESET}' for line in lines] if self._color else list(lines)
            self._write('\n'.join(styled) + '\n')
        self._block = 0

    def _stop_ticker(self) -> None:
        ticker, self._ticker = self._ticker, None
        if ticker is None: return
        self._stop.set()
        ticker.join(timeout=_TICKER_JOIN_TIMEOUT)

    def _start_ticker(self) -> None:
        if self._ticker is not None: return
        stop = threading.Event()
        self._stop = stop

        def tick() -> None:
            while not stop.wait(_TICK_INTERVAL):
                with self._lock:
                    if self._closed or self._paused or self._step is None: continue
                    if time.monotonic() - self._last_paint < _REFRESH_INTERVAL: continue
                    self._paint_step(self._step)

        self._ticker = threading.Thread(target=tick, name='sxpat-log-ticker', daemon=True)
        self._ticker.start()


log: Final[Logger] = Logger()
"""The process-wide logger: import it, do not instantiate another one."""
