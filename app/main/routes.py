from flask import Blueprint, render_template, request, redirect, url_for, flash, session, jsonify
from flask_login import current_user
from app.extensions import csrf
from app.models import CertificateVerification
from app.services.cashfree_service import CashfreeService
from app.services.external_payment_service import ExternalPaymentService

main_bp = Blueprint('main', __name__)

@main_bp.route('/')
def index():
    if current_user.is_authenticated:
        if session.get('auth_realm') == 'employee' or not current_user.is_admin_or_staff:
            return redirect(url_for('student.dashboard'))
        return redirect(url_for('admin.dashboard'))
    return redirect(url_for('auth.login'))

@main_bp.route('/internships')
def internships():
    return render_template('public/internships.html')

@main_bp.route('/internships/1-month')
def internship_1month():
    return render_template('public/internship_1month.html')

@main_bp.route('/internships/3-month')
def internship_3month():
    return render_template('public/internship_3month.html')

@main_bp.route('/verify', methods=['GET', 'POST'])
def verify_search():
    if request.method == 'POST':
        cert_id = request.form.get('certificate_id', '').strip()
        if cert_id:
            return redirect(url_for('main.verify_certificate', certificate_id=cert_id))
        flash('Please enter a valid Certificate Identification Number.', 'warning')
    return render_template('public/verify_search.html')

@main_bp.route('/verify/<certificate_id>')
def verify_certificate(certificate_id):
    cert = CertificateVerification.query.filter_by(certificate_no=certificate_id.strip()).first()
    return render_template('public/verify_result.html', cert=cert, cert_id=certificate_id)


# ─── Cashfree Webhook Handler ──────────────────────────────────────────────────

@main_bp.route('/api/payment/cashfree-webhook', methods=['POST'])
@csrf.exempt
def cashfree_webhook():
    """
    Cashfree Payment Gateway Server-to-Server Webhook.
    Reads raw payload, verifies HMAC-SHA256 signature, and idempotently fulfills verified payments.
    """
    raw_body = request.get_data()
    signature = request.headers.get('x-webhook-signature')
    timestamp = request.headers.get('x-webhook-timestamp')

    res = CashfreeService.process_webhook_event(
        raw_body=raw_body,
        signature=signature,
        timestamp=timestamp
    )

    status_code = res.get('status_code', 200 if res.get('success') else 400)
    return jsonify(res), status_code


# ─── Two-Application Architecture: External Payment Handoff Endpoints ───────────

@main_bp.route('/api/external-payment/handoff/<handoff_token>', methods=['GET'])
def get_external_payment_handoff(handoff_token):
    """
    Server-to-Server Handoff Verification API.
    Queried by the Anti-Matrix main payment processor (antimatrix.co.in)
    to obtain verified student and internship billing metadata.
    """
    from app.services.external_payment_service import ExternalPaymentService
    handoff = ExternalPaymentService.get_handoff(handoff_token)
    if not handoff:
        return jsonify({'success': False, 'valid': False, 'error': 'Payment handoff record not found.'}), 404

    if handoff.is_consumed:
        return jsonify({'success': False, 'valid': False, 'error': 'Payment handoff has already been consumed.'}), 410

    if handoff.is_expired:
        return jsonify({'success': False, 'valid': False, 'error': 'Payment handoff has expired (10-minute limit exceeded).'}), 410

    return jsonify({
        'success': True,
        'valid': True,
        'handoff': handoff.to_dict()
    }), 200


@main_bp.route('/api/external-payment/confirm', methods=['POST'])
@csrf.exempt
def confirm_external_payment():
    """
    Dedicated Authenticated Server-to-Server Payment Confirmation Endpoint.
    Called exclusively by the approved Anti-Matrix website (antimatrix.co.in)
    after Cashfree payment verification.
    
    Enforces:
    - Cryptographic HMAC-SHA256 signature verification over (timestamp + "." + raw_body).
    - Timestamp replay protection (< 300s skew).
    - Single-use handoff consumption and idempotent fulfillment.
    - Validates student ID, internship ID, fee amount, and currency INR.
    - Accepts only verified SUCCESS payments.
    - Unlocks completion certificate & experience credentials.
    """
    from app.services.external_payment_service import ExternalPaymentService
    raw_body = request.get_data()
    signature = request.headers.get('x-signature') or request.headers.get('x-antimatrix-signature') or request.headers.get('x-webhook-signature')
    timestamp = request.headers.get('x-timestamp') or request.headers.get('x-webhook-timestamp')

    res = ExternalPaymentService.confirm_payment(
        raw_body=raw_body,
        signature=signature,
        timestamp=timestamp
    )
    status_code = res.get('status_code', 200 if res.get('success') else 400)
    return jsonify(res), status_code


@main_bp.route('/api/external-payment/order-created', methods=['POST'])
@csrf.exempt
def register_external_payment_order():
    """
    Server-to-server registration called by antimatrix.co.in immediately after creating
    a Cashfree order for a valid unexpired handoff so late settlement/webhook reconciliation
    remains possible even if the 10-minute checkout window expires during payment.
    """
    from app.services.external_payment_service import ExternalPaymentService
    raw_body = request.get_data()
    signature = request.headers.get('x-signature') or request.headers.get('x-antimatrix-signature') or request.headers.get('x-webhook-signature')
    timestamp = request.headers.get('x-timestamp') or request.headers.get('x-webhook-timestamp')

    res = ExternalPaymentService.record_created_order(
        raw_body=raw_body,
        signature=signature,
        timestamp=timestamp
    )
    status_code = res.get('status_code', 200 if res.get('success') else 400)
    return jsonify(res), status_code
