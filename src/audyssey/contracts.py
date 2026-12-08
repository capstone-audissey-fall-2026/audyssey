from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Span(Model):
    start: float = Field(ge=0)
    end: float

    @model_validator(mode="after")
    def check_end(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be greater than start")
        return self


class VisualHint(Model):
    time: float
    box: tuple[float, float, float, float]
    description: str

    @model_validator(mode="after")
    def check_box(self) -> Self:
        if any(x < 0 or x > 1 for x in self.box):
            raise ValueError("box must be normalized to 0..1")
        return self


class GroundResult(Model):
    found: bool
    box: tuple[float, float, float, float] | None = None
    score: float | None = None

    @model_validator(mode="after")
    def check_box(self) -> Self:
        if self.box is not None:
            x0, y0, x1, y1 = self.box
            if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
                raise ValueError("box must be ordered and normalized to 0..1")
        return self


SourceKind = Literal["dialogue", "sfx", "music", "ambience"]


class SourcePlan(Model):
    name: str = Field(min_length=1)
    kind: SourceKind
    description: str
    spans: list[Span] = Field(default_factory=list)
    visual_hint: VisualHint | None = None


class PlanIssue(Model):
    source_name: str | None
    kind: str
    message: str


class FilterResult(Model):
    passed: bool
    scores: dict[str, float] = Field(default_factory=dict)
    reason: str = ""
    suggestion: SourcePlan | None = None


SourceStatus = Literal["pending", "running", "done", "failed", "skipped"]


Generator = Literal["internal", "elevenlabs"]


class Source(Model):
    id: str
    plan: SourcePlan
    origin: Literal["separated", "generated"] = "separated"
    # Which model generates it (generated sources only).
    generator: Generator = "internal"
    replaces: str | None = None
    track_path: str | None = None
    # Set while the track is trimmed to its spans: the full track, for undo.
    untrimmed_path: str | None = None
    filter: FilterResult | None = None
    status: SourceStatus = "pending"
    attempts: int = 0
    keep: bool = True
    gain: float = Field(default=1, ge=0, le=2)
    pitch_semitones: float = Field(default=0, ge=-12, le=12)


class Residual(Model):
    path: str | None = None
    keep: bool = True
    gain: float = Field(default=1, ge=0, le=2)


class StepStatus(Model):
    key: str
    status: Literal["pending", "running", "done", "failed", "warning"]
    round: int = 0
    max_rounds: int = 0
    message: str = ""


class RenderOutput(Model):
    mix_wav: str
    video_mp4: str
    stems: list[str]


class Job(Model):
    id: str
    video_path: str
    silent: bool = False
    duration: float = 0
    audio_path: str = ""
    mono_path: str = ""
    peaks_path: str = ""
    sources: list[Source] = Field(default_factory=list)
    # Sources the user removed; separated ones stay subtracted from the residual.
    removed: list[Source] = Field(default_factory=list)
    residual: Residual = Field(default_factory=Residual)
    plan_issues: list[PlanIssue] = Field(default_factory=list)
    steps: list[StepStatus] = Field(default_factory=list)
    outputs: RenderOutput | None = None
    # "new": uploaded and preprocessed, waiting for the user to pick a method.
    # "review": planned and validated, waiting for the user to edit and continue.
    state: Literal["new", "running", "review", "ready", "failed"] = "running"
    method: Literal["separate", "generate"] | None = None
    version: int = 0
    error: str | None = None

    def find_source(self, source_id: str) -> Source | None:
        return next((s for s in self.sources if s.id == source_id), None)

    def next_source_id(self) -> str:
        used = [
            int(s.id[1:]) for s in self.sources + self.removed if s.id[1:].isdigit()
        ]
        return f"s{max(used, default=0) + 1}"


class Keep(Model):
    type: Literal["keep"] = "keep"
    source_id: str


class Drop(Model):
    type: Literal["drop"] = "drop"
    source_id: str


class Remove(Model):
    """Delete the source from the result; a separated source's sound does not return to the residual."""

    type: Literal["remove"] = "remove"
    source_id: str


class SetGain(Model):
    type: Literal["set_gain"] = "set_gain"
    source_id: str
    gain: float = Field(ge=0, le=2)


class SetPitch(Model):
    type: Literal["set_pitch"] = "set_pitch"
    source_id: str
    semitones: float = Field(ge=-12, le=12)


class Reseparate(Model):
    type: Literal["reseparate"] = "reseparate"
    source_id: str
    description: str | None = None
    spans: list[Span] | None = None


class Trim(Model):
    """Mute the track outside its spans (undo=True restores the full track)."""

    type: Literal["trim"] = "trim"
    source_id: str
    undo: bool = False
    # Spans to keep (e.g. edited on the timeline); they become the source's spans.
    # None keeps the planned spans.
    spans: list[Span] | None = None


class Rename(Model):
    type: Literal["rename"] = "rename"
    source_id: str
    name: str = Field(min_length=1, max_length=60)


class Generate(Model):
    type: Literal["generate"] = "generate"
    source_id: str
    description: str | None = None
    generator: Generator | None = None  # None keeps the source's (internal by default)


class AddSource(Model):
    type: Literal["add_source"] = "add_source"
    plan: SourcePlan
    method: Literal["separate", "generate"] = "separate"
    generator: Generator = "internal"


class Render(Model):
    type: Literal["render"] = "render"
    include_residual_stem: bool = False


Command = Annotated[
    Keep
    | Drop
    | Remove
    | SetGain
    | SetPitch
    | Reseparate
    | Trim
    | Rename
    | Generate
    | AddSource
    | Render,
    Field(discriminator="type"),
]


def parse_command(data: dict) -> Command:
    return TypeAdapter(Command).validate_python(data)


class Clarify(Model):
    type: Literal["clarify"] = "clarify"
    question: str  # 사용자에게 보여줄 한 문장
    reason: Literal[
        "ambiguous_target", "missing_value", "composite", "unsupported", "other"
    ]


class NoCommand(Model):
    type: Literal["none"] = "none"


# Trim is a UI action; the router keeps its own command set.
RouteDecision = Annotated[
    Keep
    | Drop
    | SetGain
    | SetPitch
    | Reseparate
    | Generate
    | AddSource
    | Render
    | Clarify
    | NoCommand,
    Field(discriminator="type"),
]


def parse_decision(data: dict) -> RouteDecision:
    return TypeAdapter(RouteDecision).validate_python(data)
