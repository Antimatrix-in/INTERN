import os
import hmac
import hashlib
import base64
import json
import time
import secrets
import logging
from datetime import datetime, timedelta
from flask import current_app
from app.extensions import db
from app.models import PaymentHandoff, Payment, Internship, Student, Notification

logger = logging.getLogger(__name__)


class ExternalPaymentService:
    """
    Two-Application Payment Architecture Service for Anti-Matrix Internship Portal.
    Handles:
    - Secure payment handoff generation for approved interns
    - Handoff retrieval and query endpoints for the main Anti-Matrix website
    - Server-to-server authenticated payment confirmation with HMAC-SHA256 signature verification & replay protection
    - Safe idempotent document unlocking upon verified external payment
    """

    @classmethod
    def create_handoff(cls, student, internship):
        """
        Creates a secure, single-use, 10-minute payment handoff.
        Strict verification:
        1. Confirms student eligibility (requirements completed, submissions reviewed, admin explicitly approved).
        2. Derives fee strictly from server-side configuration (never trusted from browser).
        3. Cancels any previous pending handoffs for this internship to prevent multiple active sessions.
        4. Returns the handoff object and the target Anti-Matrix checkout URL.
        """
        if not student or not internship:
            return {'success': False, 'error': 'Invalid student or internship record.'}

        if internship.student_id != student.id:
            return {'success': False, 'error': 'Internship does not belong to the authenticated student.'}

        # Check if already paid
        if internship.is_payment_verified:
            return {
                'success': False,
                'already_paid': True,
                'error': 'Internship completion fee has already been paid and verified. Certificates are unlocked.',
                'redirect_url': current_app.config.get('ALLOWLISTED_RETURN_URL', 'https://intern.antimatrix.co.in/documents')
            }

        # Check eligibility
        if not internship.is_eligible_for_payment:
            return {
                'success': False,
                'error': 'This internship is not eligible for completion payment. Please ensure all milestones are approved by administrator.'
            }

        # Prevent multiple active simultaneous handoffs: cancel previous pending handoffs
        try:
            PaymentHandoff.query.filter_by(
                internship_id=internship.id,
                status='PENDING'
            ).update({'status': 'CANCELLED'})
            db.session.flush()
        except Exception as e:
            logger.warning(f"Notice during cancelling old handoffs: {e}")

        # Derive pricing strictly from server configuration (Base Fee + GST)
        breakdown = internship.completion_fee_breakdown
        fee_amount = float(breakdown['total_amount'])
        expiry_minutes = int(current_app.config.get('EXTERNAL_HANDOFF_EXPIRY_MINUTES', 10))
        now = datetime.utcnow()
        expires_at = now + timedelta(minutes=expiry_minutes)

        # Cryptographically secure unpredictable token & human-readable reference
        token = secrets.token_urlsafe(32)
        ref_id = f"AM-HO-{internship.id:04d}-{int(time.time())}-{secrets.token_hex(4).upper()}"

        plan_title = internship.plan.title if internship.plan else 'Project Internship'
        purpose = f"Anti-Matrix {plan_title} Completion Credential Verification"

        handoff = PaymentHandoff(
            handoff_token=token,
            reference_id=ref_id,
            student_id=student.id,
            internship_id=internship.id,
            duration_months=breakdown['duration_months'],
            base_amount=breakdown['base_amount'],
            gst_rate=breakdown['gst_rate'],
            gst_amount=breakdown['gst_amount'],
            amount=fee_amount,
            currency='INR',
            purpose=purpose,
            status='PENDING',
            is_consumed=False,
            expires_at=expires_at,
            created_at=now,
            updated_at=now
        )
        db.session.add(handoff)
        db.session.commit()

        main_checkout_base = current_app.config.get('MAIN_WEBSITE_PAYMENT_URL', 'https://antimatrix.co.in/payment/internship')
        redirect_url = f"{main_checkout_base}?token={token}&ref={ref_id}"

        return {
            'success': True,
            'handoff': handoff.to_dict(),
            'token': token,
            'handoff_token': token,
            'reference_id': ref_id,
            'redirect_url': redirect_url,
            'duration_months': breakdown['duration_months'],
            'base_amount': breakdown['base_amount'],
            'gst_rate': breakdown['gst_rate'],
            'gst_amount': breakdown['gst_amount'],
            'amount': fee_amount,
            'currency': 'INR',
            'expires_at': expires_at.isoformat(),
            'purpose': purpose
        }

    @classmethod
    def get_handoff(cls, token_or_ref):
        """Looks up a PaymentHandoff by its token or reference ID and checks expiry."""
        if not token_or_ref:
            return None

        clean_val = str(token_or_ref).strip()
        handoff = PaymentHandoff.query.filter(
            (PaymentHandoff.handoff_token == clean_val) |
            (PaymentHandoff.reference_id == clean_val)
        ).first()

        if not handoff:
            return None

        # Check and update expiry if overdue
        if handoff.status == 'PENDING' and handoff.is_expired:
            handoff.status = 'EXPIRED'
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()

        return handoff

    @classmethod
    def verify_signature(cls, signature, timestamp, raw_body):
        """
        Verifies HMAC-SHA256 signature from Anti-Matrix main website.
        Payload signed: f"{timestamp}.{raw_body}"
        Replay Protection: Validates timestamp is within 300 seconds (5 minutes).
        """
        if not signature or not timestamp or raw_body is None:
            return False

        secret = current_app.config.get('EXTERNAL_PAYMENT_SECRET', '').strip()
        if not secret:
            logger.error("EXTERNAL_PAYMENT_SECRET is not configured on Internship Portal.")
            return False

        # 1. Replay Protection: Validate timestamp skew (max 300 seconds)
        try:
            ts_float = float(timestamp)
            current_epoch = time.time()
            if abs(current_epoch - ts_float) > 300:
                logger.warning(f"Payment confirmation rejected: timestamp skew too large ({abs(current_epoch - ts_float):.1f}s).")
                return False
        except (ValueError, TypeError) as e:
            logger.warning(f"Invalid timestamp format: {e}")
            return False

        # 2. Re-compute HMAC-SHA256 over timestamp + '.' + raw_body
        try:
            if isinstance(raw_body, str):
                body_bytes = raw_body.encode('utf-8')
            else:
                body_bytes = bytes(raw_body)

            ts_bytes = str(timestamp).encode('utf-8')
            payload_to_sign = ts_bytes + b'.' + body_bytes

            expected_hmac = hmac.new(secret.encode('utf-8'), payload_to_sign, hashlib.sha256).digest()
            expected_b64 = base64.b64encode(expected_hmac).decode('utf-8')
            expected_hex = expected_hmac.hex()

            sig_clean = str(signature).strip()

            # Constant-time comparison supporting either Base64 or Hex encoding
            return hmac.compare_digest(expected_b64, sig_clean) or hmac.compare_digest(expected_hex, sig_clean.lower())
        except Exception as e:
            logger.error(f"Error computing HMAC signature: {e}")
            return False

    @classmethod
    def record_created_order(cls, raw_body=None, signature=None, timestamp=None, data=None):
        """
        Records a Cashfree order created by antimatrix.co.in for an active unexpired handoff.
        This enables safe reconciliation later even if the 10-minute checkout handoff expires
        before Cashfree finishes async settlement or webhook delivery.
        """
        if isinstance(raw_body, bytes):
            body_str = raw_body.decode('utf-8')
        elif raw_body is not None:
            body_str = str(raw_body)
        elif data is not None:
            body_str = json.dumps(data)
            raw_body = body_str.encode('utf-8')
        else:
            body_str = "{}"
            raw_body = b"{}"

        if not cls.verify_signature(signature, timestamp, raw_body):
            return {
                'success': False,
                'error': 'Authentication failed: Invalid HMAC signature or expired timestamp.',
                'status_code': 401
            }

        try:
            if data is None:
                data = json.loads(body_str)
        except Exception as e:
            return {'success': False, 'error': f'Malformed JSON payload: {str(e)}', 'status_code': 400}

        handoff_token = data.get('handoff_token')
        reference_id = data.get('reference_id')
        cashfree_order_id = data.get('cashfree_order_id') or data.get('order_id')
        if not (handoff_token or reference_id) or not cashfree_order_id:
            return {'success': False, 'error': 'Missing handoff identifier or cashfree_order_id.', 'status_code': 400}

        handoff = cls.get_handoff(handoff_token or reference_id)
        if not handoff:
            return {'success': False, 'error': 'Payment handoff record not found.', 'status_code': 404}
        if handoff.is_consumed:
            return {'success': True, 'message': 'Handoff already consumed.', 'status_code': 200}
        if handoff.is_expired:
            return {'success': False, 'error': 'Cannot register new order against expired handoff.', 'status_code': 410}

        existing = Payment.query.filter(
            (Payment.cashfree_order_id == cashfree_order_id) |
            (Payment.order_id == cashfree_order_id)
        ).first()
        now = datetime.utcnow()
        if not existing:
            payment_rec = Payment(
                student_id=handoff.student_id,
                internship_id=handoff.internship_id,
                duration_months=handoff.duration_months,
                base_amount=handoff.base_amount,
                gst_rate=handoff.gst_rate,
                gst_amount=handoff.gst_amount,
                order_id=cashfree_order_id,
                cashfree_order_id=cashfree_order_id,
                cashfree_payment_session_id=data.get('payment_session_id'),
                amount=float(handoff.amount),
                currency='INR',
                status='PENDING',
                payment_status='pending',
                gateway='cashfree_external',
                handoff_reference=handoff.reference_id,
                created_at=now,
                updated_at=now
            )
            db.session.add(payment_rec)
            handoff.payment_id = payment_rec.id
            handoff.updated_at = now
            db.session.commit()
        return {'success': True, 'order_id': cashfree_order_id, 'reference_id': handoff.reference_id, 'status_code': 200}

    @classmethod
    def confirm_payment(cls, raw_body=None, signature=None, timestamp=None, skip_sig_check=False, data=None):
        """
        Server-to-server payment confirmation endpoint handler.
        Called by Anti-Matrix after Cashfree payment verification.
        Validates:
        - HMAC signature & replay protection
        - Single-use, unexpired handoff reference
        - Student and internship association
        - Cashfree order ID & transaction ID
        - Amount and currency (INR)
        - Payment status SUCCESS
        - Idempotency for duplicate notifications
        """
        if isinstance(raw_body, bytes):
            body_str = raw_body.decode('utf-8')
        elif raw_body is not None:
            body_str = str(raw_body)
        elif data is not None:
            body_str = json.dumps(data)
            raw_body = body_str.encode('utf-8')
        else:
            body_str = "{}"
            raw_body = b"{}"

        # 1. Signature Verification
        if not skip_sig_check:
            if not cls.verify_signature(signature, timestamp, raw_body):
                return {
                    'success': False,
                    'error': 'Authentication failed: Invalid HMAC signature or expired timestamp.',
                    'status_code': 401
                }

        # 2. Parse JSON body
        try:
            if data is None:
                data = json.loads(body_str)
        except Exception as e:
            return {'success': False, 'error': f'Malformed JSON payload: {str(e)}', 'status_code': 400}

        # 3. Extract and check parameters
        handoff_token = data.get('handoff_token')
        reference_id = data.get('reference_id')
        student_id = data.get('student_id')
        internship_id = data.get('internship_id')
        cashfree_order_id = data.get('cashfree_order_id') or data.get('order_id')
        cf_payment_id = data.get('cf_payment_id') or data.get('transaction_id')
        amount = data.get('amount')
        currency = str(data.get('currency', 'INR')).upper()
        payment_status = str(data.get('payment_status', '')).upper()
        gateway_env = str(data.get('gateway_env') or 'sandbox').strip().lower()
        if gateway_env == 'prod':
            gateway_env = 'production'

        if current_app.config.get('INTERNSHIP_REQUIRE_PRODUCTION_PAYMENT', False) and gateway_env != 'production':
            return {
                'success': False,
                'error': 'Production Cashfree payment verification is required; sandbox/test payments cannot unlock credentials.',
                'status_code': 400
            }

        if not handoff_token and not reference_id:
            return {'success': False, 'error': 'Missing handoff_token or reference_id.', 'status_code': 400}

        if payment_status != 'SUCCESS':
            return {
                'success': False,
                'error': f'Payment confirmation rejected: Only verified SUCCESS payments are accepted (received: {payment_status}).',
                'status_code': 400
            }

        if not cashfree_order_id or not cf_payment_id:
            return {'success': False, 'error': 'Missing Cashfree order ID or transaction ID.', 'status_code': 400}

        # 4. Lookup handoff record
        handoff = PaymentHandoff.query.filter(
            (PaymentHandoff.handoff_token == handoff_token) if handoff_token else (PaymentHandoff.reference_id == reference_id)
        ).first()

        if not handoff:
            return {'success': False, 'error': 'Payment handoff record not found.', 'status_code': 404}

        # 5. Idempotency Check: Was this exact payment already confirmed?
        if handoff.is_consumed:
            existing_payment = Payment.query.filter_by(cashfree_order_id=cashfree_order_id).first()
            env_matches = (
                not current_app.config.get('INTERNSHIP_REQUIRE_PRODUCTION_PAYMENT', False)
                or (existing_payment and existing_payment.gateway_env == 'production')
            )
            if existing_payment and existing_payment.internship_id == handoff.internship_id and existing_payment.payment_status == 'paid' and env_matches:
                logger.info(f"Duplicate payment confirmation for order {cashfree_order_id}. Returning idempotent success.")
                return {
                    'success': True,
                    'message': 'Payment already confirmed and credentials unlocked.',
                    'already_confirmed': True,
                    'documents_unlocked': True,
                    'order_id': cashfree_order_id,
                    'reference_id': handoff.reference_id,
                    'redirect_url': current_app.config.get('ALLOWLISTED_RETURN_URL', 'https://intern.antimatrix.co.in/documents'),
                    'status_code': 200
                }
            return {
                'success': False,
                'error': 'Handoff token has already been consumed by a previous transaction.',
                'status_code': 409
            }

        # 6. Expiry check: Allow reconciliation ONLY for a legitimate payment against an already-created order
        if handoff.is_expired:
            existing_order_for_handoff = Payment.query.filter_by(
                handoff_reference=handoff.reference_id,
                cashfree_order_id=cashfree_order_id
            ).first()
            can_reconcile = bool(existing_order_for_handoff)
            if not can_reconcile and data.get('reconcile_existing_order'):
                order_created_raw = data.get('order_created_at')
                if order_created_raw:
                    try:
                        parsed_created = datetime.fromisoformat(str(order_created_raw).replace('Z', '+00:00'))
                        if parsed_created.tzinfo is not None:
                            parsed_created = parsed_created.replace(tzinfo=None)
                        if parsed_created <= handoff.expires_at:
                            can_reconcile = True
                    except Exception:
                        pass
            if not can_reconcile:
                handoff.status = 'EXPIRED'
                db.session.commit()
                return {'success': False, 'error': 'Payment handoff has expired. Please initiate a new claim.', 'status_code': 400}
            logger.info(f"Reconciling verified payment {cashfree_order_id} for expired unconsumed handoff {handoff.reference_id}")

        # 7. Association Validation
        if student_id is not None and int(student_id) != handoff.student_id:
            return {'success': False, 'error': 'Student identity mismatch for this handoff.', 'status_code': 400}

        if internship_id is not None and int(internship_id) != handoff.internship_id:
            return {'success': False, 'error': 'Internship record mismatch for this handoff.', 'status_code': 400}

        # 8. Amount and Currency Validation
        if amount is None or abs(float(amount) - float(handoff.amount)) > 0.01:
            return {
                'success': False,
                'error': f'Payment amount mismatch: expected {handoff.amount:.2f}, received {amount}.',
                'status_code': 400
            }

        if currency != 'INR':
            return {'success': False, 'error': f'Currency mismatch: expected INR, received {currency}.', 'status_code': 400}

        # 9. State Transition & Safe Database Fulfillment
        try:
            now = datetime.utcnow()
            handoff.is_consumed = True
            handoff.status = 'CONSUMED'
            handoff.consumed_at = now
            handoff.updated_at = now

            # Check if Payment record already exists with this order_id
            payment_rec = Payment.query.filter(
                (Payment.cashfree_order_id == cashfree_order_id) |
                (Payment.order_id == cashfree_order_id)
            ).first()

            if not payment_rec:
                payment_rec = Payment(
                    student_id=handoff.student_id,
                    internship_id=handoff.internship_id,
                    duration_months=data.get('duration_months') or handoff.duration_months,
                    base_amount=data.get('base_amount') if data.get('base_amount') is not None else handoff.base_amount,
                    gst_rate=data.get('gst_rate') if data.get('gst_rate') is not None else handoff.gst_rate,
                    gst_amount=data.get('gst_amount') if data.get('gst_amount') is not None else handoff.gst_amount,
                    order_id=cashfree_order_id,
                    cashfree_order_id=cashfree_order_id,
                    transaction_id=str(cf_payment_id),
                    cf_payment_id=str(cf_payment_id),
                    amount=float(handoff.amount),
                    currency='INR',
                    status='SUCCESSFUL',
                    payment_status='paid',
                    gateway='cashfree_external',
                    gateway_env=gateway_env,
                    handoff_reference=handoff.reference_id,
                    paid_at=now,
                    created_at=now,
                    updated_at=now,
                    gateway_response=body_str
                )
                db.session.add(payment_rec)
                db.session.flush()
            else:
                payment_rec.internship_id = handoff.internship_id
                payment_rec.student_id = handoff.student_id
                payment_rec.duration_months = data.get('duration_months') or handoff.duration_months
                payment_rec.base_amount = data.get('base_amount') if data.get('base_amount') is not None else handoff.base_amount
                payment_rec.gst_rate = data.get('gst_rate') if data.get('gst_rate') is not None else handoff.gst_rate
                payment_rec.gst_amount = data.get('gst_amount') if data.get('gst_amount') is not None else handoff.gst_amount
                payment_rec.amount = float(handoff.amount)
                payment_rec.status = 'SUCCESSFUL'
                payment_rec.payment_status = 'paid'
                payment_rec.gateway_env = gateway_env
                payment_rec.transaction_id = str(cf_payment_id)
                payment_rec.cf_payment_id = str(cf_payment_id)
                payment_rec.handoff_reference = handoff.reference_id
                payment_rec.paid_at = now
                payment_rec.updated_at = now
                payment_rec.gateway_response = body_str

            handoff.payment_id = payment_rec.id

            # Safe document issuance
            student = handoff.student
            internship = handoff.internship
            if internship and student:
                from app.services.document_service import DocumentService
                DocumentService.issue_all_eligible_documents(internship, student)

                # Send success notification
                if student.user:
                    notif = Notification(
                        user_id=student.user.id,
                        title='Payment Verified — Credentials Unlocked! 🎓',
                        message=(
                            f'Your internship completion fee (Order: {cashfree_order_id}) was verified successfully '
                            f'via Anti-Matrix payment gateway. Your verified credentials are ready for download.'
                        ),
                        type='SUCCESS',
                        link='/documents'
                    )
                    db.session.add(notif)

            db.session.commit()
            logger.info(f"External payment successfully confirmed for handoff {handoff.reference_id}, order {cashfree_order_id}.")

            return {
                'success': True,
                'message': 'Payment confirmed and credentials unlocked successfully.',
                'documents_unlocked': True,
                'order_id': cashfree_order_id,
                'reference_id': handoff.reference_id,
                'student_id': handoff.student_id,
                'internship_id': handoff.internship_id,
                'redirect_url': current_app.config.get('ALLOWLISTED_RETURN_URL', 'https://intern.antimatrix.co.in/documents'),
                'status_code': 200
            }
        except Exception as e:
            db.session.rollback()
            logger.error(f"Database error during external payment confirmation: {e}")
            return {'success': False, 'error': f'Database error confirming payment: {str(e)}', 'status_code': 500}
