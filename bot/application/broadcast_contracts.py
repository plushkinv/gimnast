"""Provider-safe broadcast editing and monitoring models."""
from typing import Annotated, Literal
from pydantic import Field
from bot.application.contracts import PublicModel, Version, RequestKey
from bot.application.marketing_contracts import Audience


class BroadcastMaterial(PublicModel):
    kind: Literal['none', 'message', 'poll']
    text: str = ''
    has_photo: bool = False
    photo_id: str | None = None
    question: str = ''
    options: list[str] = Field(default_factory=list)
    poll_type: Literal['regular', 'quiz'] = 'regular'
    is_anonymous: bool = True
    allows_multiple_answers: bool = False
    generated: bool = False


class BroadcastStyle(PublicModel):
    schema_version: Literal[1] = 1
    tone: Literal['friendly_professional', 'professional', 'friendly', 'empathetic', 'formal', 'informal'] = 'friendly_professional'
    address: Literal['polite_you', 'informal_you', 'neutral'] = 'polite_you'
    emoji_level: Literal['none', 'low', 'medium', 'high'] = 'medium'
    length: Literal['compact', 'standard', 'detailed'] = 'compact'
    headline: Literal['none', 'bold', 'emoji_bold'] = 'emoji_bold'
    paragraphs: Literal['short', 'standard'] = 'short'
    cta: Literal['direct_calm', 'direct', 'soft', 'none'] = 'direct_calm'
    use_lists: bool = True
    custom_instructions: Annotated[str, Field(max_length=1000)] = ''


class BroadcastState(PublicModel):
    stage_exists: bool
    stage_expired: bool
    generation: str | None
    stage_revision: int
    config_revision: int
    config_conflict: bool
    dirty_fields: tuple[str, ...]
    material: BroadcastMaterial
    audience: Audience
    recipient_count: int
    ready_to_launch: bool
    has_validation_error: bool
    in_progress: bool
    style: BroadcastStyle
    style_rewrite_required: bool


class BroadcastVersion(PublicModel):
    expected_stage_revision: Version
    expected_generation: RequestKey


class BroadcastMessageInput(BroadcastVersion):
    message_text: Annotated[str, Field(min_length=1, max_length=16000)]
    media_action: Literal['keep', 'remove'] = 'keep'


class BroadcastPhotoInput(BroadcastVersion):
    file_id: Annotated[str, Field(pattern=r'^[a-f0-9]{32}$')] | None


class BroadcastStyleInput(BroadcastVersion):
    style_scope: Literal['default', 'one_off']
    style_patch: BroadcastStyle


class BroadcastPoll(PublicModel):
    question: Annotated[str, Field(min_length=1, max_length=300)]
    options: Annotated[list[Annotated[str, Field(min_length=1, max_length=100)]], Field(min_length=2, max_length=12)]
    poll_type: Literal['regular', 'quiz'] = 'regular'
    is_anonymous: bool = True
    allows_multiple_answers: bool = False
    correct_option_id: Annotated[int, Field(ge=0, le=11)] | None = None
    explanation: Annotated[str, Field(max_length=200)] = ''


class BroadcastPollInput(BroadcastVersion):
    poll: BroadcastPoll


class BroadcastAudienceInput(BroadcastVersion):
    audience: Audience


class BroadcastConfirmation(PublicModel):
    token: str
    recipient_count: int
    expires_at: int


class BroadcastLaunchInput(PublicModel):
    token: RequestKey


class BroadcastRun(PublicModel):
    run_id: str
    status: str
    recipient_count: int
    sent_count: int
    failed_count: int
    blocked_count: int
    started_at: str
    finished_at: str | None


class BroadcastStop(PublicModel):
    status: Literal['stop_requested', 'stale_reset', 'idle']
