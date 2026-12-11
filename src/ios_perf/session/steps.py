"""Step markers and journeys.

A step starts when it is marked and runs until the next step starts or the run ends. Time is run
seconds (since recording started). Second ``i`` of the timeseries belongs to the last step that
started at or before ``i`` -- the same rule `analysis.aggregate.step_metrics` uses for its windows.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ios_perf.model import Step

MAX_NAME_LEN = 64
_NAME_RE = re.compile(r"^[\w][\w .:/()+-]*$")


class StepError(ValueError):
    pass


def validate_step_name(name: str) -> str:
    """Trimmed name; letters, digits, spaces and ``_ - . : / ( ) +``, at most 64 characters."""
    clean = " ".join(name.split())
    if not clean:
        raise StepError("a step needs a name")
    if len(clean) > MAX_NAME_LEN:
        raise StepError(f"step names are at most {MAX_NAME_LEN} characters")
    if not _NAME_RE.match(clean):
        raise StepError(
            f"invalid step name {clean!r}: use letters, digits, spaces and _ - . : / ( ) +"
        )
    return clean


@dataclass(frozen=True)
class StepMark:
    name: str
    t: float  # run seconds


@dataclass
class StepTimeline:
    """Step marks of one run. `clock` returns the current run time in seconds."""

    clock: Callable[[], float]
    marks: list[StepMark] = field(default_factory=list)

    def mark(self, name: str) -> StepMark:
        mark = StepMark(validate_step_name(name), round(max(0.0, self.clock()), 3))
        self.marks.append(mark)
        return mark

    @property
    def current(self) -> str | None:
        return self.marks[-1].name if self.marks else None

    def column(self, seconds: int) -> list[str | None]:
        """The step of each run second (None before the first step)."""
        out: list[str | None] = []
        j = -1
        ordered = sorted(self.marks, key=lambda m: m.t)
        for i in range(seconds):
            while j + 1 < len(ordered) and ordered[j + 1].t <= i:
                j += 1
            out.append(ordered[j].name if j >= 0 else None)
        return out

    def to_steps(self, run_end_s: float | None) -> list[Step]:
        """`Step` entries with start/end (metrics are filled by `step_metrics`)."""
        ordered = sorted(self.marks, key=lambda m: m.t)
        steps = []
        for i, m in enumerate(ordered):
            end = ordered[i + 1].t if i + 1 < len(ordered) else run_end_s
            steps.append(
                Step(
                    name=m.name,
                    startS=m.t,
                    endS=end,
                    durationMs=None if end is None else round((end - m.t) * 1000),
                )
            )
        return steps


@dataclass(frozen=True)
class Journey:
    """Expected steps of a scenario, so names stay the same from run to run."""

    steps: list[str]
    app: str | None = None
    name: str | None = None


def load_journey(path: Path) -> Journey:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise StepError(f"cannot read journey {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise StepError(f"journey {path} must be a mapping with a 'steps' list")
    unknown = set(data) - {"app", "steps", "name"}
    if unknown:
        raise StepError(f"journey {path}: unknown keys {sorted(unknown)}")
    raw = data.get("steps")
    if not isinstance(raw, list) or not raw:
        raise StepError(f"journey {path} needs a non-empty 'steps' list")
    steps = [validate_step_name(str(s)) for s in raw]
    if len(set(steps)) != len(steps):
        raise StepError(f"journey {path} lists a step twice")
    app = data.get("app")
    name = data.get("name")
    return Journey(
        steps=steps,
        app=None if app is None else str(app),
        name=None if name is None else str(name),
    )


@dataclass
class JourneyCursor:
    """Which journey step comes next. Marking a step by name moves the cursor past it."""

    journey: Journey
    index: int = 0

    @property
    def next_step(self) -> str | None:
        return self.journey.steps[self.index] if self.index < len(self.journey.steps) else None

    @property
    def done(self) -> bool:
        return self.index >= len(self.journey.steps)

    def advance(self, marked: str) -> bool:
        """Record that `marked` started. Returns False when it is not in the journey."""
        if marked in self.journey.steps:
            self.index = max(self.index, self.journey.steps.index(marked) + 1)
            return True
        return False

    def prompt(self) -> str:
        n = len(self.journey.steps)
        if self.done:
            return "All journey steps marked. Press Enter to stop the run (or Ctrl+C)."
        return f"Next step {self.index + 1}/{n}: {self.next_step!r}. Press Enter to start it."
