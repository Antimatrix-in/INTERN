from decimal import Decimal, ROUND_HALF_UP
from flask import current_app


def calculate_completion_fee_breakdown(
    duration_months=1,
    base_fee_override=None,
    gst_percent_override=None,
) -> dict:
    """
    Authoritative server-side Decimal pricing calculator for post-internship completion fees.
    Applies GST once using exact paise / 2-decimal ROUND_HALF_UP arithmetic.

    1 Month: Base Rs 199.00 + 18% GST Rs 35.82 = Total Rs 234.82 (23482 paise)
    3 Months: Base Rs 499.00 + 18% GST Rs 89.82 = Total Rs 588.82 (58882 paise)
    """
    try:
        months = int(duration_months or 1)
    except Exception:
        months = 1
    if months not in (1, 3):
        months = 3 if months >= 3 else 1

    if base_fee_override is not None:
        raw_base = base_fee_override
    else:
        default_1m = 199.00
        default_3m = 499.00
        try:
            if months == 3:
                raw_base = current_app.config.get('COMPLETION_FEE_3_MONTH', default_3m)
            else:
                raw_base = current_app.config.get('COMPLETION_FEE_1_MONTH', default_1m)
        except Exception:
            raw_base = default_3m if months == 3 else default_1m

    if gst_percent_override is not None:
        raw_gst = gst_percent_override
    else:
        try:
            raw_gst = current_app.config.get('COMPLETION_GST_PERCENT', 18.00)
        except Exception:
            raw_gst = 18.00

    base_dec = Decimal(str(raw_base)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    gst_pct_dec = Decimal(str(raw_gst)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    gst_dec = (base_dec * gst_pct_dec / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    total_dec = (base_dec + gst_dec).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    paise = int((total_dec * Decimal('100')).to_integral_value(rounding=ROUND_HALF_UP))

    doc_label = (
        'Internship Completion Certificate & Experience Letter'
        if months >= 3
        else 'Internship Completion Certificate'
    )

    return {
        'duration_months': months,
        'base_amount': float(base_dec),
        'gst_rate': float(gst_pct_dec),
        'gst_amount': float(gst_dec),
        'total_amount': float(total_dec),
        'amount_paise': paise,
        'formatted_base': f"₹{base_dec:.2f}",
        'formatted_gst': f"₹{gst_dec:.2f}",
        'formatted_total': f"₹{total_dec:.2f}",
        'document_scope_label': doc_label,
    }
