"""Typed access to the existing Telegram broadcast lifecycle."""
from bot.application.errors import _input, _required, BusinessError
from bot.application.domain_base import gate, public
from bot.application.broadcast_contracts import (
    BroadcastState, BroadcastMaterial, BroadcastVersion, BroadcastMessageInput, BroadcastPollInput,
    BroadcastAudienceInput, BroadcastConfirmation, BroadcastLaunchInput, BroadcastRun, BroadcastStop,
    BroadcastStyleInput, BroadcastPhotoInput,
)
from bot.application.marketing_contracts import Audience
from bot.application.contracts import RequestKey
from bot.services import broadcast, broadcast_editor as editor
from bot.services.broadcast_validation import BroadcastValidationError


def edit(operation, *args, **kwargs):
    try:
        result = operation(*args, **kwargs)
    except (ValueError, BroadcastValidationError):
        raise BusinessError('invalid_request') from None
    if isinstance(result, dict) and result.get('status') not in {None, 'ok', 'saved'}:
        raise BusinessError('invalid_request' if result['status'] == 'error' else 'conflict')
    return result


class BroadcastAPI:
    def broadcast_state(self) -> BroadcastState:
        gate(self.execution, 'core.marketing.broadcast')
        row = editor.get_broadcast_editor_state(self.execution)
        return BroadcastState(**{k: row[k] for k in ('stage_exists', 'stage_expired', 'stage_revision', 'config_revision',
                              'config_conflict', 'ready_to_launch')},
            generation=row['generation'] if row['stage_exists'] else None, dirty_fields=tuple(row['dirty_fields']),
            material=BroadcastMaterial(**row['material']), audience=_input(Audience, row['audience']['audience']),
            recipient_count=row['audience']['recipient_count'], has_validation_error=bool(row['validation_error']),
            in_progress=broadcast.is_broadcast_in_progress(), style=row['style']['effective'],
            style_rewrite_required=row['style']['rewrite_required'])

    def create_broadcast_draft(self) -> BroadcastState:
        gate(self.execution, 'core.marketing.broadcast', mutation=True)
        edit(editor.ensure_broadcast_editor_stage, self.execution)
        return self.broadcast_state()

    def stage_broadcast_message(self, **values) -> BroadcastState:
        gate(self.execution, 'core.marketing.broadcast', mutation=True)
        body = _input(BroadcastMessageInput, values)
        edit(editor._stage_message, self.execution, body.expected_stage_revision, body.model_dump())
        return self.broadcast_state()

    def stage_broadcast_poll(self, **values) -> BroadcastState:
        gate(self.execution, 'core.marketing.broadcast', mutation=True)
        body = _input(BroadcastPollInput, values)
        edit(editor._stage_poll, self.execution, body.expected_stage_revision, body.model_dump())
        return self.broadcast_state()

    def stage_broadcast_photo(self, **values) -> BroadcastState:
        gate(self.execution, 'core.marketing.broadcast', mutation=True)
        edit(editor.stage_broadcast_file, self.execution, **_input(BroadcastPhotoInput, values).model_dump())
        return self.broadcast_state()

    def stage_broadcast_style(self, **values) -> BroadcastState:
        gate(self.execution, 'core.marketing.broadcast', mutation=True)
        body = _input(BroadcastStyleInput, values)
        edit(editor._stage_style, self.execution, body.expected_stage_revision, body.model_dump())
        return self.broadcast_state()

    def stage_broadcast_audience(self, **values) -> BroadcastState:
        gate(self.execution, 'core.marketing.broadcast', mutation=True)
        body = _input(BroadcastAudienceInput, values)
        edit(editor._stage_audience, self.execution, body.expected_stage_revision, body.model_dump(by_alias=True))
        return self.broadcast_state()

    def save_broadcast_draft(self, **values) -> BroadcastState:
        gate(self.execution, 'core.marketing.broadcast', mutation=True)
        edit(editor.save_broadcast_editor_stage, self.execution, **_input(BroadcastVersion, values).model_dump())
        return self.broadcast_state()

    def discard_broadcast_draft(self, **values) -> BroadcastState:
        gate(self.execution, 'core.marketing.broadcast', mutation=True)
        body = _input(BroadcastVersion, values)
        from database.db_broadcast_editor import get_broadcast_editor_snapshot, delete_broadcast_editor_stage
        snapshot = get_broadcast_editor_snapshot(self.execution.actor_id)
        stage = editor._parse_stage(snapshot['stage'])
        if stage is None or stage['generation'] != body.expected_generation or stage['stage_revision'] != body.expected_stage_revision:
            raise BusinessError('conflict')
        if not delete_broadcast_editor_stage(self.execution.actor_id, expected_raw_stage=snapshot['stage']):
            raise BusinessError('conflict')
        return self.broadcast_state()

    def confirm_broadcast_draft(self, **values) -> BroadcastConfirmation:
        gate(self.execution, 'core.marketing.broadcast', mutation=True)
        body = _input(BroadcastVersion, values)
        stage, _ = edit(editor.ensure_broadcast_editor_stage, self.execution)
        if stage['generation'] != body.expected_generation or stage['stage_revision'] != body.expected_stage_revision or stage['dirty_fields']:
            raise BusinessError('conflict')
        return public(BroadcastConfirmation, edit(editor.create_broadcast_confirmation, self.execution, expected_stage=stage))

    async def launch_broadcast(self, **values) -> BroadcastRun:
        gate(self.execution, 'core.marketing.broadcast', mutation=True)
        body = _input(BroadcastLaunchInput, values)
        from database.db_marketing import get_broadcast_run_record
        existing = get_broadcast_run_record(broadcast.broadcast_run_identity(self.execution.actor_id, body.token))
        if existing is not None:
            return public(BroadcastRun, existing)
        from bot.application.ports import current_presentation, DeliveryError
        from bot.services.broadcast_content import load_broadcast_content
        port = current_presentation()
        if port is None:
            raise BusinessError('presentation_unavailable')
        try:
            port.validate_broadcast_delivery(load_broadcast_content() or {}, execution=self.execution)
        except DeliveryError as exc:
            raise BusinessError(exc.code) from None
        try:
            launch = await broadcast.start_broadcast(self.execution, body.token)
        except (broadcast.BroadcastAlreadyRunning, broadcast.BroadcastConfirmationExpired):
            existing = get_broadcast_run_record(broadcast.broadcast_run_identity(self.execution.actor_id, body.token))
            if existing is not None:
                return public(BroadcastRun, existing)
            raise BusinessError('conflict') from None
        port.dispatch_broadcast(launch, execution=self.execution)
        return public(BroadcastRun, get_broadcast_run_record(launch.run_id))

    def broadcast_run(self, run_id) -> BroadcastRun:
        gate(self.execution, 'core.marketing.broadcast')
        from database.db_marketing import get_broadcast_run_record
        return public(BroadcastRun, _required(get_broadcast_run_record(_input(RequestKey, run_id))))

    async def stop_broadcast(self) -> BroadcastStop:
        gate(self.execution, 'core.marketing.broadcast', mutation=True)
        return BroadcastStop(status=await broadcast.request_broadcast_stop_or_reset(self.execution))
