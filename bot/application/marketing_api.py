"""Marketing operations shared by account applications and extensions."""
import hashlib
import json

from bot.application.contracts import Identifier, Page, RequestKey
from bot.application.errors import _input, BusinessError
from bot.application.domain_base import gate, call, acall, public, page, pagination
from bot.application.marketing_contracts import (
    PromoInput, PromoUpdate, PromoSnapshot, CouponInput, CouponSnapshot, CouponBatchInput, ReferralCode,
    ReferralOverview, ReferralReward, RewardTotal, ReferralLevel, ReferralProgram,
    AutomaticCoupons, LapsedCampaign, CampaignStats, StatusCount, Audience, AudiencePreview,
)
from bot.services import marketing, promotions
from database import db_marketing as records
from database.requests import get_setting


def referral_program_snapshot(enabled, levels):
    return ReferralProgram(enabled=enabled, levels=[public(ReferralLevel, {
        **row, 'configuration': json.loads(row['configuration_json'])}) for row in levels])


class MarketingAPI:
    def coupons(self, *, offset=0, limit=25) -> Page[CouponSnapshot]:
        gate(self.execution)
        return page(CouponSnapshot, records.list_coupon_deliveries(
            recipient_user_id=self.execution.actor_id, **pagination(offset, limit)))

    def referral_overview(self) -> ReferralOverview:
        gate(self.execution)
        row = marketing.get_referral_overview(self.execution)
        return ReferralOverview(referral_code=row['referral_code'], direct_referrals=row['direct_referrals'],
                                rewards=tuple(RewardTotal(**item) for item in row['rewards']))

    def create_referral_code(self) -> ReferralCode:
        gate(self.execution, mutation=True)
        return ReferralCode(referral_code=call(marketing.ensure_referral_code, self.execution))

    def bind_referral(self, **values) -> ReferralOverview:
        gate(self.execution, mutation=True)
        call(marketing.bind_referral, self.execution, _input(ReferralCode, values).referral_code)
        return self.referral_overview()

    def referral_rewards(self, *, offset=0, limit=25) -> Page[ReferralReward]:
        gate(self.execution)
        return page(ReferralReward, records.list_referral_rewards(
            beneficiary_user_id=self.execution.actor_id, **pagination(offset, limit)))

    def admin_promos(self, *, include_archived=False, offset=0, limit=25) -> Page[PromoSnapshot]:
        gate(self.execution)
        if type(include_archived) is not bool:
            raise BusinessError('invalid_request')
        return page(PromoSnapshot, call(promotions.list_promo_codes, execution=self.execution,
            include_archived=include_archived, **pagination(offset, limit)))

    def create_promo(self, **values) -> PromoSnapshot:
        gate(self.execution, 'core.promotions.manage', mutation=True)
        return public(PromoSnapshot, call(promotions.create_promo_code,
                      _input(PromoInput, values).model_dump(), execution=self.execution))

    def update_promo(self, promo_id, **values) -> PromoSnapshot:
        gate(self.execution, 'core.promotions.manage', mutation=True)
        body = _input(PromoUpdate, values)
        try:
            row = call(promotions.update_promo_code, _input(Identifier, promo_id),
                       body.model_dump(exclude={'expected_version'}), execution=self.execution,
                       expected_version=body.expected_version)
        except RuntimeError as exc:
            if str(exc) != 'promo code changed concurrently':
                raise
            raise BusinessError('conflict') from None
        return public(PromoSnapshot, row)

    def admin_coupons(self, *, recipient_user_id=None, offset=0, limit=25) -> Page[CouponSnapshot]:
        gate(self.execution, 'core.marketing.manage')
        return page(CouponSnapshot, records.list_coupon_deliveries(
            recipient_user_id=_input(Identifier, recipient_user_id) if recipient_user_id is not None else None,
            **pagination(offset, limit)))

    async def issue_coupon(self, **values) -> CouponSnapshot:
        gate(self.execution, 'core.marketing.manage', mutation=True)
        body = _input(CouponInput, values)
        source_key = 'application.' + hashlib.sha256(
            f'{self.execution.actor_id}:{body.idempotency_key}'.encode()).hexdigest()
        coupon, _ = await acall(marketing.issue_coupon, execution=self.execution, source_key=source_key,
                                **body.model_dump(exclude={'idempotency_key'}))
        return public(CouponSnapshot, coupon)

    async def issue_coupon_batch(self, **values) -> Page[CouponSnapshot]:
        gate(self.execution, 'core.marketing.manage', mutation=True)
        body = _input(CouponBatchInput, values)
        key = 'application.' + hashlib.sha256(f'{self.execution.actor_id}:{body.idempotency_key}'.encode()).hexdigest()
        rows = await acall(marketing.issue_coupon_batch, body.recipient_user_ids, execution=self.execution, batch_key=key,
                          **body.model_dump(exclude={'recipient_user_ids', 'idempotency_key'}))
        return Page[CouponSnapshot](items=tuple(public(CouponSnapshot, row) for row in rows), total=len(rows))

    def referral_program(self) -> ReferralProgram:
        gate(self.execution, 'core.marketing.manage')
        return referral_program_snapshot(get_setting('referral_program_enabled') == '1', records.list_referral_levels())

    def configure_referral_program(self, **values) -> ReferralProgram:
        gate(self.execution, 'core.marketing.manage', mutation=True)
        row = call(marketing.configure_referral_program, execution=self.execution,
                   **_input(ReferralProgram, values).model_dump())
        return referral_program_snapshot(row['program_enabled'], row['levels'])

    def automatic_coupons(self) -> AutomaticCoupons:
        gate(self.execution, 'core.marketing.manage')
        return AutomaticCoupons(enabled=get_setting('auto_coupon_enabled') == '1',
            discount_percent=int(get_setting('auto_coupon_discount_percent') or 10),
            lifetime_seconds=int(get_setting('auto_coupon_lifetime_seconds') or 2592000))

    def configure_automatic_coupons(self, **values) -> AutomaticCoupons:
        gate(self.execution, 'core.marketing.manage', mutation=True)
        body = _input(AutomaticCoupons, values)
        call(marketing.configure_automatic_coupons, body.model_dump(), execution=self.execution)
        return body

    def lapsed_campaign(self) -> CampaignStats:
        gate(self.execution, 'core.marketing.manage')
        row = records.get_lapsed_campaign_stats()
        return CampaignStats(campaign=LapsedCampaign(**row['campaign']), pending=row['pending'],
                             deliveries=tuple(StatusCount(**item) for item in row['deliveries']),
                             occurrences=tuple(StatusCount(**item) for item in row['occurrences']))

    def configure_lapsed_campaign(self, **values) -> LapsedCampaign:
        gate(self.execution, 'core.marketing.manage', mutation=True)
        return LapsedCampaign(**call(marketing.set_lapsed_access_campaign,
                              _input(LapsedCampaign, values).model_dump(), execution=self.execution))

    def preview_audience(self, **values) -> AudiencePreview:
        gate(self.execution, 'core.marketing.broadcast')
        body = _input(Audience, values)
        normalized = call(records.normalize_audience_contract, body.model_dump(by_alias=True))
        return AudiencePreview(audience=_input(Audience, normalized),
                               recipient_count=call(records.count_users_for_typed_broadcast,
                                                    normalized, execution=self.execution))
