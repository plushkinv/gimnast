"""Marketing routes over the shared application operations."""
from __future__ import annotations
from aiohttp_pydantic.oas.typing import r200
from bot.application.contracts import Identifier, Offset, Limit, Page
from bot.application.marketing_contracts import (
    CouponSnapshot, ReferralOverview, ReferralCode, ReferralReward, PromoSnapshot, PromoInput,
    PromoUpdate, CouponInput, CouponBatchInput, ReferralProgram, AutomaticCoupons, CampaignStats, LapsedCampaign,
    Audience, AudiencePreview,
)
from .protocol import http_access
from .routes_common import routes, typed, api, response, EmptyInput
from bot.application.broadcast_contracts import BroadcastStyleInput, BroadcastPhotoInput, BroadcastState


@routes.post('/api/v1/admin/coupons/batch', name='coupons.batch')
@typed
@http_access('user')
async def coupon_batch(request, body: CouponBatchInput) -> r200[Page[CouponSnapshot]]:
    """Issue one content-bound coupon batch atomically.

    Tags: marketing
    """
    return response(await api(request).issue_coupon_batch(**body.model_dump()))


@routes.put('/api/v1/admin/broadcast/draft/photo', name='broadcast.photo')
@typed
@http_access('user')
async def broadcast_photo(request, body: BroadcastPhotoInput) -> r200[BroadcastState]:
    """Bind an owned photo to the current version of the broadcast draft.

    Tags: marketing
    """
    return response(api(request).stage_broadcast_photo(**body.model_dump()))


@routes.put('/api/v1/admin/broadcast/draft/style', name='broadcast.style')
@typed
@http_access('user')
async def broadcast_style(request, body: BroadcastStyleInput) -> r200[BroadcastState]:
    """Edit the persistent or one-off broadcast style.

    Tags: marketing
    """
    return response(api(request).stage_broadcast_style(**body.model_dump()))


@routes.get("/api/v1/coupons", name="marketing.coupons")
@typed
@http_access("user")
async def coupons(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[CouponSnapshot]]:
    """Coupons with current account authority.

    Tags: marketing
    """
    return response(api(request).coupons(offset=offset, limit=limit))


@routes.get("/api/v1/referrals", name="marketing.referrals")
@typed
@http_access("user")
async def referrals(request) -> r200[ReferralOverview]:
    """Referrals with current account authority.

    Tags: marketing
    """
    return response(api(request).referral_overview())


@routes.post("/api/v1/referrals/code", name="marketing.referral_code")
@typed
@http_access("user")
async def referral_code(request, body: EmptyInput) -> r200[ReferralCode]:
    """Referral code with current account authority.

    Tags: marketing
    """
    return response(api(request).create_referral_code())


@routes.post("/api/v1/referrals/binding", name="marketing.referral_bind")
@typed
@http_access("user")
async def referral_bind(request, body: ReferralCode) -> r200[ReferralOverview]:
    """Referral bind with current account authority.

    Tags: marketing
    """
    return response(api(request).bind_referral(**body.model_dump()))


@routes.get("/api/v1/referrals/rewards", name="marketing.referral_rewards")
@typed
@http_access("user")
async def referral_rewards(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[ReferralReward]]:
    """Referral rewards with current account authority.

    Tags: marketing
    """
    return response(api(request).referral_rewards(offset=offset, limit=limit))


@routes.get("/api/v1/admin/promos", name="marketing.promos")
@typed
@http_access("user")
async def promos(request, include_archived: bool = False, offset: Offset = 0, limit: Limit = 25) -> r200[Page[PromoSnapshot]]:
    """Promos with current account authority.

    Tags: marketing
    """
    return response(api(request).admin_promos(include_archived=include_archived, offset=offset, limit=limit))


@routes.post("/api/v1/admin/promos", name="marketing.promo_create")
@typed
@http_access("user")
async def promo_create(request, body: PromoInput) -> r200[PromoSnapshot]:
    """Promo create with current account authority.

    Tags: marketing
    """
    return response(api(request).create_promo(**body.model_dump()))


@routes.put("/api/v1/admin/promos/{promo_id}", name="marketing.promo_update")
@typed
@http_access("user")
async def promo_update(request, promo_id: Identifier, /, body: PromoUpdate) -> r200[PromoSnapshot]:
    """Promo update with current account authority.

    Tags: marketing
    """
    return response(api(request).update_promo(promo_id, **body.model_dump()))


@routes.get("/api/v1/admin/coupons", name="marketing.coupons_admin")
@typed
@http_access("user")
async def coupons_admin(request, recipient_user_id: Identifier | None = None, offset: Offset = 0, limit: Limit = 25) -> r200[Page[CouponSnapshot]]:
    """Coupons admin with current account authority.

    Tags: marketing
    """
    return response(api(request).admin_coupons(recipient_user_id=recipient_user_id, offset=offset, limit=limit))


@routes.post("/api/v1/admin/coupons", name="marketing.coupon_issue")
@typed
@http_access("user")
async def coupon_issue(request, body: CouponInput) -> r200[CouponSnapshot]:
    """Coupon issue with current account authority.

    Tags: marketing
    """
    return response(await api(request).issue_coupon(**body.model_dump()))


@routes.get("/api/v1/admin/referrals", name="marketing.program")
@typed
@http_access("user")
async def program(request) -> r200[ReferralProgram]:
    """Program with current account authority.

    Tags: marketing
    """
    return response(api(request).referral_program())


@routes.put("/api/v1/admin/referrals", name="marketing.program_save")
@typed
@http_access("user")
async def program_save(request, body: ReferralProgram) -> r200[ReferralProgram]:
    """Program save with current account authority.

    Tags: marketing
    """
    return response(api(request).configure_referral_program(**body.model_dump()))


@routes.get("/api/v1/admin/coupons/automatic", name="marketing.automatic")
@typed
@http_access("user")
async def automatic(request) -> r200[AutomaticCoupons]:
    """Automatic with current account authority.

    Tags: marketing
    """
    return response(api(request).automatic_coupons())


@routes.put("/api/v1/admin/coupons/automatic", name="marketing.automatic_save")
@typed
@http_access("user")
async def automatic_save(request, body: AutomaticCoupons) -> r200[AutomaticCoupons]:
    """Automatic save with current account authority.

    Tags: marketing
    """
    return response(api(request).configure_automatic_coupons(**body.model_dump()))


@routes.get("/api/v1/admin/marketing/lapsed-campaign", name="marketing.campaign")
@typed
@http_access("user")
async def campaign(request) -> r200[CampaignStats]:
    """Campaign with current account authority.

    Tags: marketing
    """
    return response(api(request).lapsed_campaign())


@routes.put("/api/v1/admin/marketing/lapsed-campaign", name="marketing.campaign_save")
@typed
@http_access("user")
async def campaign_save(request, body: LapsedCampaign) -> r200[LapsedCampaign]:
    """Campaign save with current account authority.

    Tags: marketing
    """
    return response(api(request).configure_lapsed_campaign(**body.model_dump()))


@routes.post("/api/v1/admin/marketing/audience/preview", name="marketing.audience")
@typed
@http_access("user")
async def audience(request, body: Audience) -> r200[AudiencePreview]:
    """Audience with current account authority.

    Tags: marketing
    """
    return response(api(request).preview_audience(**body.model_dump(by_alias=True)))


from bot.application.broadcast_contracts import (
    BroadcastState, BroadcastVersion, BroadcastMessageInput, BroadcastPollInput, BroadcastAudienceInput,
    BroadcastConfirmation, BroadcastLaunchInput, BroadcastRun, BroadcastStop,
)
from bot.application.contracts import RequestKey


@routes.get("/api/v1/admin/broadcast", name="broadcast.state")
@typed
@http_access("user")
async def broadcast_state(request) -> r200[BroadcastState]:
    """Broadcast state through the shared lifecycle.

    Tags: marketing
    """
    return response(api(request).broadcast_state())


@routes.post("/api/v1/admin/broadcast/draft", name="broadcast.create")
@typed
@http_access("user")
async def broadcast_create(request, body: EmptyInput) -> r200[BroadcastState]:
    """Broadcast create through the shared lifecycle.

    Tags: marketing
    """
    return response(api(request).create_broadcast_draft())


@routes.put("/api/v1/admin/broadcast/draft/message", name="broadcast.message")
@typed
@http_access("user")
async def broadcast_message(request, body: BroadcastMessageInput) -> r200[BroadcastState]:
    """Broadcast message through the shared lifecycle.

    Tags: marketing
    """
    return response(api(request).stage_broadcast_message(**body.model_dump()))


@routes.put("/api/v1/admin/broadcast/draft/poll", name="broadcast.poll")
@typed
@http_access("user")
async def broadcast_poll(request, body: BroadcastPollInput) -> r200[BroadcastState]:
    """Broadcast poll through the shared lifecycle.

    Tags: marketing
    """
    return response(api(request).stage_broadcast_poll(**body.model_dump()))


@routes.put("/api/v1/admin/broadcast/draft/audience", name="broadcast.audience")
@typed
@http_access("user")
async def broadcast_audience(request, body: BroadcastAudienceInput) -> r200[BroadcastState]:
    """Broadcast audience through the shared lifecycle.

    Tags: marketing
    """
    return response(api(request).stage_broadcast_audience(**body.model_dump(by_alias=True)))


@routes.post("/api/v1/admin/broadcast/draft/save", name="broadcast.save")
@typed
@http_access("user")
async def broadcast_save(request, body: BroadcastVersion) -> r200[BroadcastState]:
    """Broadcast save through the shared lifecycle.

    Tags: marketing
    """
    return response(api(request).save_broadcast_draft(**body.model_dump()))


@routes.delete("/api/v1/admin/broadcast/draft", name="broadcast.discard")
@typed
@http_access("user")
async def broadcast_discard(request, body: BroadcastVersion) -> r200[BroadcastState]:
    """Broadcast discard through the shared lifecycle.

    Tags: marketing
    """
    return response(api(request).discard_broadcast_draft(**body.model_dump()))


@routes.post("/api/v1/admin/broadcast/draft/confirmation", name="broadcast.confirm")
@typed
@http_access("user")
async def broadcast_confirm(request, body: BroadcastVersion) -> r200[BroadcastConfirmation]:
    """Broadcast confirm through the shared lifecycle.

    Tags: marketing
    """
    return response(api(request).confirm_broadcast_draft(**body.model_dump()))


@routes.post("/api/v1/admin/broadcast/stop", name="broadcast.stop")
@typed
@http_access("user")
async def broadcast_stop(request, body: EmptyInput) -> r200[BroadcastStop]:
    """Broadcast stop through the shared lifecycle.

    Tags: marketing
    """
    return response(await api(request).stop_broadcast())


@routes.get("/api/v1/admin/broadcast/runs/{run_id}", name="broadcast.run")
@typed
@http_access("user")
async def broadcast_run(request, run_id: RequestKey, /) -> r200[BroadcastRun]:
    """Broadcast run through the shared lifecycle.

    Tags: marketing
    """
    return response(api(request).broadcast_run(run_id))


@routes.post('/api/v1/admin/broadcast/runs', name='broadcast.launch')
@typed
@http_access('user')
async def broadcast_launch(request, body: BroadcastLaunchInput) -> r200[BroadcastRun]:
    """Launch one immutable Telegram broadcast; a repeated token returns its run.

    Tags: marketing
    """
    from bot.application.ports import presentation_scope
    with presentation_scope(request.app['gimnast_web'].presentation):
        return response(await api(request).launch_broadcast(**body.model_dump()))
