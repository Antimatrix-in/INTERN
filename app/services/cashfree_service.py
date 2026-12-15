import os
import hmac
import hashlib
import base64
import json
import time
import logging
from datetime import datetime
import requests
from flask import current_app
from app.extensions import db
from app.models import Payment, Internship, Student, Notification

logger = logging.getLogger(__name__)


class CashfreeService:
    """
    Enterprise Cashfree Payment Gateway Service for Anti-Matrix Internship Portal.
    Implements:
    - Server-side authenticated order creation with strict parameter enforcement
    - Hosted Cashfree checkout session resolution
    - Independent server-to-server payment verification (never trusts frontend callback)
    - Cryptographic webhook HMAC-SHA256 signature verification & idempotent event handling
    """

    SANDBOX_BASE_URL = 'https://sandbox.cashfree.com/pg'
    PRODUCTION_BASE_URL = 'https://api.cashfree.com/pg'

    @classmethod
    def get_config(cls):
        """Retrieve Cashfree configuration from application settings."""
        app_id = current_app.config.get('CASHFREE_APP_ID', os.environ.get('CASHFREE_APP_ID', '')).strip()
        secret_key = current_app.config.get('CASHFREE_SECRET_KEY', os.environ.get('CASHFREE_SECRET_KEY', '')).strip()
        env = current_app.config.get('CASHFREE_ENV', os.environ.get('CASHFREE_ENV', 'TEST')).strip().upper()
        api_version = current_app.config.get('CASHFREE_API_VERSION', os.environ.get('CASHFREE_API_VERSION', '2023-08-01')).strip()
        webhook_secret = current_app.config.get('CASHFREE_WEBHOOK_SECRET', os.environ.get('CASHFREE_WEBHOOK_SECRET', '')).strip()

        base_url = cls.PRODUCTION_BASE_URL if env == 'PROD' else cls.SANDBOX_BASE_URL
        return {
            'app_id': app_id,
            'secret_key': secret_key,
            'env': env,
            'api_version': api_version,
            'webhook_secret': webhook_secret or secret_key,
            'base_url': base_url,
            'is_live_configured': bool(app_id and secret_key)
        }

    @classmethod
    def get_headers(cls):
        """Build standard Cashfree PG authentication headers."""
        cfg = cls.get_config()
        return {
            'x-client-id': cfg['app_id'],
            'x-client-secret': cfg['secret_key'],
            'x-api-version': cfg['api_version'],
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        }

    @classmethod
    def get_completion_fee(cls, internship):
        """Authoritatively calculate server-side completion fee based on internship plan."""
        if not internship or not internship.plan:
            return float(current_app.config.get('COMPLETION_FEE_1_MONTH', 1.0))
        if internship.plan.duration_months == 3:
            return float(current_app.config.get('COMPLETION_FEE_3_MONTH', 1.0))
        return float(current_app.config.get('COMPLETION_FEE_1_MONTH', 1.0))

    @classmethod
    def create_order(cls, student, internship, return_url=None):
        """
        Creates a Cashfree hosted checkout order.
        Strict verification:
        1. Confirms student eligibility (requirements completed, reviews done, admin approved).
        2. Retrieves fee server-side (₹1 default or configured).
        3. Creates payment record in database with status 'pending'.
        4. Calls Cashfree PG API /orders.
        5. Returns payment_session_id for Cashfree Web SDK.
        """
        if not internship or not student:
            return {'success': False, 'error': 'Invalid student or internship record.'}

        # Check eligibility
        if not internship.is_eligible_for_payment:
            return {
                'success': False,
                'error': 'This internship is not eligible for completion payment. Please ensure all milestones are approved by administrator.'
            }

        # Check if already successfully paid
        if internship.is_payment_verified:
            return {
                'success': False,
                'already_paid': True,
                'error': 'Internship completion fee has already been paid and verified.'
            }

        fee_amount = cls.get_completion_fee(internship)
        cfg = cls.get_config()
        order_id = f"AM-PAY-{internship.id:04d}-{student.id:04d}-{int(time.time())}"

        # Clean customer details
        user = student.user
        cust_phone = (user.phone or '9999999999').replace(' ', '').replace('-', '')
        if not cust_phone.startswith('+') and len(cust_phone) == 10:
            cust_phone = f"+91{cust_phone}"
        elif len(cust_phone) < 10:
            cust_phone = "+919999999999"

        # Check for existing pending payment record or create new
        existing_payment = Payment.query.filter_by(
            student_id=student.id,
            internship_id=internship.id,
            payment_status='pending'
        ).order_by(Payment.id.desc()).first()

        payment_session_id = None
        gateway_response = None

        if cfg['is_live_configured']:
            endpoint = f"{cfg['base_url']}/orders"
            payload = {
                'order_id': order_id,
                'order_amount': float(fee_amount),
                'order_currency': 'INR',
                'customer_details': {
                    'customer_id': f"CUST_{student.student_uid or student.id}",
                    'customer_name': user.full_name or user.name or 'Anti Matrix Intern',
                    'customer_email': user.email,
                    'customer_phone': cust_phone[-10:]  # 10 digits for Indian mobile
                },
                'order_meta': {
                    'return_url': return_url or f"{current_app.config.get('BASE_URL', '')}/payment/callback?order_id={order_id}"
                },
                'order_note': f"Anti-Matrix {internship.plan.title if internship.plan else 'Internship'} Completion Fee"
            }

            try:
                resp = requests.post(
                    endpoint,
                    headers=cls.get_headers(),
                    json=payload,
                    timeout=15
                )
                resp_data = resp.json()
                gateway_response = resp.text

                if resp.status_code in (200, 201) and resp_data.get('payment_session_id'):
                    payment_session_id = resp_data['payment_session_id']
                    order_id = resp_data.get('order_id', order_id)
                else:
                    err_msg = resp_data.get('message', 'Cashfree order creation failed.')
                    logger.error(f"Cashfree order creation error: {err_msg}")
                    return {'success': False, 'error': f"Payment gateway error: {err_msg}"}
            except Exception as e:
                logger.error(f"Cashfree API connection error: {e}")
                return {'success': False, 'error': f"Failed to connect to Cashfree payment gateway: {str(e)}"}
        else:
            # Deterministic Sandbox / Testing Session simulation for offline or mock tests
            logger.info("Cashfree live credentials not configured. Initializing simulated sandbox session.")
            payment_session_id = f"session_mock_cf_{order_id}"
            gateway_response = json.dumps({'simulated': True, 'mode': 'sandbox', 'order_id': order_id})

        # Save payment record to database
        try:
            payment_rec = Payment(
                student_id=student.id,
                internship_id=internship.id,
                application_id=internship.application_id,
                order_id=order_id,
                cashfree_order_id=order_id,
                cashfree_payment_session_id=payment_session_id,
                amount=float(fee_amount),
                currency='INR',
                payment_status='pending',
                status='PENDING',
                gateway='cashfree',
                gateway_response=gateway_response,
                created_at=datetime.utcnow()
            )
            db.session.add(payment_rec)
            db.session.commit()

            return {
                'success': True,
                'order_id': order_id,
                'payment_session_id': payment_session_id,
                'amount': float(fee_amount),
                'currency': 'INR',
                'cf_env': 'sandbox' if cfg['env'] != 'PROD' else 'production',
                'is_simulated': not cfg['is_live_configured']
            }
        except Exception as e:
            db.session.rollback()
            logger.error(f"Failed to record payment row: {e}")
            return {'success': False, 'error': f"Database error creating payment record: {str(e)}"}

    @classmethod
    def verify_order_payment(cls, order_id, student_id=None, allow_simulated=False):
        """
        Independently verifies payment status for order_id using Cashfree server-to-server API.
        Never trusts redirect parameters from the browser.
        Returns dict with verification results and unlocks documents if paid.
        """
        if not order_id:
            return {'success': False, 'error': 'Missing order_id for payment verification.'}

        order_id_clean = str(order_id).strip()
        payment_rec = Payment.query.filter(
            (Payment.cashfree_order_id == order_id_clean) |
            (Payment.order_id == order_id_clean)
        ).first()

        if not payment_rec:
            return {'success': False, 'error': f'No payment record found for order {order_id_clean}.'}

        # Ownership verification
        if student_id is not None and payment_rec.student_id != student_id:
            logger.warning(f"Payment ownership mismatch: expected {student_id}, found {payment_rec.student_id}")
            return {'success': False, 'error': 'Payment record does not belong to the authenticated student.'}

        # Idempotency check: if already verified as paid
        if str(payment_rec.payment_status).lower() in ('paid', 'success', 'successful'):
            # Ensure documents exist even if previously marked paid
            cls._ensure_documents_issued(payment_rec)
            return {
                'success': True,
                'already_verified': True,
                'payment_status': 'paid',
                'amount': payment_rec.amount,
                'transaction_id': payment_rec.cf_payment_id or payment_rec.transaction_id,
                'order_id': payment_rec.cashfree_order_id
            }

        cfg = cls.get_config()
        is_paid = False
        cf_payment_id = None
        gateway_data = {}

        if cfg['is_live_configured']:
            endpoint = f"{cfg['base_url']}/orders/{order_id_clean}/payments"
            try:
                resp = requests.get(endpoint, headers=cls.get_headers(), timeout=15)
                if resp.status_code == 200:
                    payments_list = resp.json()
                    gateway_data['payments'] = payments_list
                    # Find any payment with status SUCCESS
                    if isinstance(payments_list, list):
                        for p in payments_list:
                            p_status = str(p.get('payment_status', '')).upper()
                            p_curr = str(p.get('payment_currency', 'INR')).upper()
                            p_amt = float(p.get('payment_amount', 0))

                            # Verify currency, amount, and status
                            if (p_status == 'SUCCESS' and
                                p_curr == 'INR' and
                                abs(p_amt - float(payment_rec.amount)) < 0.01):
                                is_paid = True
                                cf_payment_id = str(p.get('cf_payment_id', ''))
                                break
                            elif p_status in ('FAILED', 'USER_DROPPED', 'CANCELLED'):
                                payment_rec.payment_status = 'failed'
                                payment_rec.status = 'FAILED'
                else:
                    logger.warning(f"Cashfree order verification API returned {resp.status_code}: {resp.text}")
            except Exception as e:
                logger.error(f"Error calling Cashfree verification endpoint: {e}")
                return {'success': False, 'error': f"Failed to contact payment gateway: {str(e)}"}
        elif allow_simulated or current_app.config.get('TESTING'):
            # Allow clean simulation in test/sandbox development environments
            is_paid = True
            cf_payment_id = f"CF-MOCK-TXN-{int(time.time())}"
            gateway_data = {'simulated_verification': True}

        if is_paid:
            try:
                now = datetime.utcnow()
                payment_rec.payment_status = 'paid'
                payment_rec.status = 'SUCCESSFUL'
                payment_rec.cf_payment_id = cf_payment_id
                payment_rec.transaction_id = cf_payment_id
                payment_rec.paid_at = now
                payment_rec.updated_at = now
                payment_rec.gateway_response = json.dumps(gateway_data)

                # Safe document generation & unlock
                cls._ensure_documents_issued(payment_rec)

                # Send success notification
                student = payment_rec.student
                if student and student.user:
                    notif = Notification(
                        user_id=student.user.id,
                        title='Payment Successful — Certificates Unlocked!',
                        message=f'Your payment of ₹{payment_rec.amount:.0f} (Order ID: {payment_rec.cashfree_order_id}) was verified successfully. Your completion credentials are now available for download.',
                        type='SUCCESS',
                        link='/documents'
                    )
                    db.session.add(notif)

                db.session.commit()
                return {
                    'success': True,
                    'payment_status': 'paid',
                    'transaction_id': cf_payment_id,
                    'amount': payment_rec.amount,
                    'order_id': payment_rec.cashfree_order_id
                }
            except Exception as e:
                db.session.rollback()
                logger.error(f"Database error fulfilling verified payment: {e}")
                return {'success': False, 'error': f"Database error updating payment status: {str(e)}"}
        else:
            db.session.commit()
            return {
                'success': False,
                'payment_status': payment_rec.payment_status,
                'error': 'Payment verification returned incomplete or unsuccessful status.'
            }

    @classmethod
    def verify_webhook_signature(cls, signature, timestamp, raw_body):
        """
        Verifies Cashfree webhook signature using standard HMAC-SHA256.
        Formula: HMAC_SHA256(timestamp + raw_body, webhook_secret) encoded as Base64.
        """
        if not signature or not timestamp or raw_body is None:
            return False

        cfg = cls.get_config()
        secret = cfg['webhook_secret']
        if not secret:
            # If in testing without secret configured, reject unless explicit test bypass
            if current_app.config.get('TESTING') and signature == 'TEST_VALID_SIGNATURE':
                return True
            return False

        try:
            if isinstance(raw_body, str):
                body_bytes = raw_body.encode('utf-8')
            else:
                body_bytes = bytes(raw_body)

            ts_bytes = str(timestamp).encode('utf-8')
            payload = ts_bytes + body_bytes

            computed_hmac = hmac.new(
                secret.encode('utf-8'),
                payload,
                hashlib.sha256
            ).digest()
            computed_signature = base64.b64encode(computed_hmac).decode('utf-8')

            return hmac.compare_digest(computed_signature, str(signature).strip())
        except Exception as e:
            logger.error(f"Webhook signature calculation error: {e}")
            return False

    @classmethod
    def process_webhook_event(cls, raw_body, signature=None, timestamp=None):
        """
        Processes Cashfree webhook payload idempotently.
        Supports standard PAYMENT_SUCCESS_WEBHOOK, ORDER_PAID_SUCCESS, etc.
        """
        # Validate signature and timestamp
        if not signature or not timestamp:
            logger.warning("Cashfree webhook rejected: Missing signature or timestamp header.")
            return {'success': False, 'error': 'Missing x-webhook-signature or x-webhook-timestamp header.', 'status_code': 401}

        if not cls.verify_webhook_signature(signature, timestamp, raw_body):
            logger.warning("Cashfree webhook signature verification failed.")
            return {'success': False, 'error': 'Invalid webhook signature.', 'status_code': 401}

        try:
            if isinstance(raw_body, bytes):
                raw_body = raw_body.decode('utf-8')
            payload = json.loads(raw_body)
        except Exception as e:
            return {'success': False, 'error': f'Malformed JSON body: {str(e)}', 'status_code': 400}

        # Extract event type and data object
        event_type = payload.get('type') or payload.get('event') or ''
        data = payload.get('data', payload)

        order_obj = data.get('order', {})
        payment_obj = data.get('payment', {})

        order_id = order_obj.get('order_id') or data.get('order_id')
        payment_status = payment_obj.get('payment_status') or data.get('payment_status') or ''
        cf_payment_id = payment_obj.get('cf_payment_id') or data.get('cf_payment_id')

        if not order_id:
            return {'success': False, 'error': 'Missing order_id in webhook data.', 'status_code': 400}

        payment_rec = Payment.query.filter(
            (Payment.cashfree_order_id == order_id) |
            (Payment.order_id == order_id)
        ).first()

        if not payment_rec:
            logger.warning(f"Webhook received for unknown order: {order_id}")
            return {'success': True, 'message': 'Order not tracked in this portal.'}

        # Idempotent processing
        if str(payment_rec.payment_status).lower() in ('paid', 'success', 'successful'):
            logger.info(f"Webhook: Order {order_id} already marked paid. Skipping.")
            return {'success': True, 'message': 'Order already processed.'}

        if str(payment_status).upper() == 'SUCCESS' or str(event_type).upper() in ('PAYMENT_SUCCESS_WEBHOOK', 'ORDER_PAID_SUCCESS'):
            # Security verification: Validate amount and currency
            pay_amt = float(payment_obj.get('payment_amount') or order_obj.get('order_amount') or 0)
            pay_curr = str(payment_obj.get('payment_currency') or order_obj.get('order_currency') or 'INR').upper()
            if abs(pay_amt - float(payment_rec.amount)) > 0.01 or pay_curr != 'INR':
                logger.warning(f"Webhook amount/currency mismatch for order {order_id}: got {pay_amt} {pay_curr}, expected {payment_rec.amount} INR")
                return {'success': False, 'error': 'Payment amount or currency mismatch.', 'status_code': 400}

            now = datetime.utcnow()
            payment_rec.payment_status = 'paid'
            payment_rec.status = 'SUCCESSFUL'
            payment_rec.cf_payment_id = str(cf_payment_id) if cf_payment_id else payment_rec.cf_payment_id
            payment_rec.transaction_id = payment_rec.cf_payment_id
            payment_rec.paid_at = now
            payment_rec.updated_at = now
            payment_rec.gateway_response = raw_body

            cls._ensure_documents_issued(payment_rec)
            db.session.commit()
            logger.info(f"Webhook: Order {order_id} verified and fulfilled successfully.")
            return {'success': True, 'message': 'Payment fulfilled.'}
        elif str(payment_status).upper() in ('FAILED', 'CANCELLED', 'USER_DROPPED'):
            payment_rec.payment_status = 'failed'
            payment_rec.status = 'FAILED'
            payment_rec.updated_at = datetime.utcnow()
            db.session.commit()
            return {'success': True, 'message': 'Payment marked as failed.'}

        return {'success': True, 'message': 'Webhook received.'}

    @classmethod
    def _ensure_documents_issued(cls, payment_rec):
        """Internal helper: safely triggers PDF generation and verification records once paid."""
        try:
            student = payment_rec.student
            internship = payment_rec.internship or (student.active_internship if student else None)
            if not student or not internship:
                return

            from app.services.document_service import DocumentService
            DocumentService.issue_all_eligible_documents(internship, student)
        except Exception as e:
            logger.error(f"Error during document issuance for payment {payment_rec.id}: {e}")
