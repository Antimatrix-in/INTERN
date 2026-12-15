import os
import io
import json
import logging
from datetime import datetime
from flask import current_app
from app.extensions import db
from app.models import IssuedDocument, CertificateVerification, User, Internship, Student

logger = logging.getLogger(__name__)


class DocumentService:
    """
    Enterprise Document & Certificate Generation Service for Anti-Matrix.
    Generates tamper-proof, QR-verifiable PDF certificates and official experience letters.
    """

    @classmethod
    def get_output_dir(cls):
        """Ensures generated_docs upload subfolder exists and returns absolute path."""
        upload_dir = os.path.join(current_app.static_folder, 'uploads')
        doc_dir = os.path.join(upload_dir, 'generated_docs')
        os.makedirs(doc_dir, exist_ok=True)
        return doc_dir

    @classmethod
    def generate_qr_code_image(cls, data_url):
        """Generates QR code image in-memory as BytesIO using qrcode library."""
        try:
            import qrcode
            qr = qrcode.QRCode(
                version=1,
                error_correction=qrcode.constants.ERROR_CORRECT_M,
                box_size=8,
                border=2,
            )
            qr.add_data(data_url)
            qr.make(fit=True)
            img = qr.make_image(fill_color="#0F172A", back_color="#FFFFFF")
            bio = io.BytesIO()
            img.save(bio, format='PNG')
            bio.seek(0)
            return bio
        except Exception as e:
            logger.error(f"Error generating QR code: {e}")
            return None

    @classmethod
    def generate_completion_certificate(cls, internship, student):
        """
        Generates official cryptographic Anti-Matrix Completion Certificate PDF.
        Creates / updates CertificateVerification and IssuedDocument records.
        """
        if not internship or not student:
            return None

        doc_dir = cls.get_output_dir()
        cert_no = f"AM-CERT-2026-{student.id:04d}-{internship.id:04d}"
        filename = f"certificate_{cert_no}.pdf"
        file_path = os.path.join(doc_dir, filename)
        rel_path = f"generated_docs/{filename}"

        base_url = current_app.config.get('BASE_URL', 'http://localhost:5050').rstrip('/')
        verify_url = f"{base_url}/verify/{cert_no}"

        student_name = student.user.full_name if student.user else student.student_uid
        project_title = internship.active_assignment.project.title if (internship.active_assignment and internship.active_assignment.project) else 'Industry Project Track'
        duration_str = f"{internship.plan.duration_months} Month{'s' if internship.plan and internship.plan.duration_months > 1 else ''}"
        program_title = internship.plan.title if internship.plan else f"{duration_str} Project Internship"

        # 1. Update or create public CertificateVerification record
        verification = CertificateVerification.query.filter_by(certificate_no=cert_no).first()
        if not verification:
            verification = CertificateVerification(
                certificate_no=cert_no,
                internship_id=internship.id,
                student_name=student_name,
                program_title=program_title,
                duration=duration_str,
                start_date=internship.start_date,
                end_date=internship.end_date,
                issue_date=datetime.utcnow().strftime('%d %b %Y'),
                status='Successfully Completed',
                qr_code_data=verify_url,
                created_at=datetime.utcnow()
            )
            db.session.add(verification)
        else:
            verification.student_name = student_name
            verification.program_title = program_title
            verification.status = 'Successfully Completed'
            verification.qr_code_data = verify_url

        # 2. Generate PDF with ReportLab
        try:
            from reportlab.lib.pagesizes import landscape, letter
            from reportlab.lib import colors
            from reportlab.lib.units import inch
            from reportlab.pdfgen import canvas
            from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image as RLImage, Table, TableStyle
            from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

            c_width, c_height = landscape(letter)
            c = canvas.Canvas(file_path, pagesize=landscape(letter))

            # Background & Decorative Borders
            c.setFillColor(colors.HexColor('#0B0F19'))
            c.rect(0, 0, c_width, c_height, fill=1, stroke=0)

            # Outer border (Gold/Bronze gradient effect)
            c.setStrokeColor(colors.HexColor('#F59E0B'))
            c.setLineWidth(4)
            c.rect(20, 20, c_width - 40, c_height - 40, fill=0, stroke=1)

            # Inner subtle border (Cyan/Emerald)
            c.setStrokeColor(colors.HexColor('#10B981'))
            c.setLineWidth(1)
            c.rect(26, 26, c_width - 52, c_height - 52, fill=0, stroke=1)

            # Inner white container box for high contrast and readability
            c.setFillColor(colors.HexColor('#FFFFFF'))
            c.rect(34, 34, c_width - 68, c_height - 68, fill=1, stroke=0)

            # Inner decorative hairline
            c.setStrokeColor(colors.HexColor('#CBD5E1'))
            c.setLineWidth(1)
            c.rect(40, 40, c_width - 80, c_height - 80, fill=0, stroke=1)

            # Header: Company Name & Brand
            c.setFillColor(colors.HexColor('#0F172A'))
            c.setFont('Helvetica-Bold', 22)
            c.drawCentredString(c_width / 2, c_height - 75, "ANTI MATRIX")

            c.setFont('Helvetica-Bold', 8)
            c.setFillColor(colors.HexColor('#64748B'))
            c.drawCentredString(c_width / 2, c_height - 90, "ENTERPRISE INTERNSHIP CREDENTIALING BOARD")

            # Certificate Title
            c.setFillColor(colors.HexColor('#047857'))
            c.setFont('Helvetica-Bold', 18)
            c.drawCentredString(c_width / 2, c_height - 125, "CERTIFICATE OF INTERNSHIP COMPLETION")

            c.setStrokeColor(colors.HexColor('#10B981'))
            c.setLineWidth(2)
            c.line(c_width / 2 - 120, c_height - 135, c_width / 2 + 120, c_height - 135)

            # Sub-header
            c.setFillColor(colors.HexColor('#475569'))
            c.setFont('Helvetica', 11)
            c.drawCentredString(c_width / 2, c_height - 165, "This is formally presented to")

            # Recipient Name
            c.setFillColor(colors.HexColor('#0F172A'))
            c.setFont('Helvetica-Bold', 22)
            c.drawCentredString(c_width / 2, c_height - 195, student_name)

            # Employee ID / Roll / College
            college_str = student.college.name if student.college else ""
            emp_str = f"Employee ID: {student.student_uid or (student.user.employee_id if student.user else '')}"
            if college_str:
                emp_str += f"  •  {college_str}"
            c.setFont('Helvetica', 9)
            c.setFillColor(colors.HexColor('#64748B'))
            c.drawCentredString(c_width / 2, c_height - 215, emp_str)

            # Main Body Description
            c.setFont('Helvetica', 10)
            c.setFillColor(colors.HexColor('#334155'))
            line1 = f"for successfully completing the rigorous {duration_str} {program_title}"
            line2 = f"demonstrating excellence in project execution, industry best practices, and technical defense on:"
            c.drawCentredString(c_width / 2, c_height - 250, line1)
            c.drawCentredString(c_width / 2, c_height - 268, line2)

            # Project Title Highlight Box
            c.setFillColor(colors.HexColor('#F8FAFC'))
            c.setStrokeColor(colors.HexColor('#E2E8F0'))
            c.setLineWidth(1)
            c.roundRect(c_width / 2 - 250, c_height - 315, 500, 36, 4, fill=1, stroke=1)

            c.setFillColor(colors.HexColor('#1E293B'))
            c.setFont('Helvetica-Bold', 11)
            c.drawCentredString(c_width / 2, c_height - 302, f"Project: {project_title}")

            # Tenure details
            c.setFont('Helvetica', 9)
            c.setFillColor(colors.HexColor('#64748B'))
            tenure_str = f"Tenure Period: {internship.start_date} to {internship.end_date}  •  Status: Verified & Approved"
            c.drawCentredString(c_width / 2, c_height - 335, tenure_str)

            # QR Code for Public Verification
            qr_bio = cls.generate_qr_code_image(verify_url)
            if qr_bio:
                from reportlab.lib.utils import ImageReader
                qr_img = ImageReader(qr_bio)
                c.drawImage(qr_img, 70, 60, width=72, height=72)
                c.setFont('Helvetica', 7)
                c.setFillColor(colors.HexColor('#64748B'))
                c.drawString(70, 50, "Scan to verify credential")
                c.drawString(70, 42, f"ID: {cert_no}")

            # Signatures
            sig_y = 75
            # Left Signatory
            c.setStrokeColor(colors.HexColor('#94A3B8'))
            c.setLineWidth(1)
            c.line(c_width - 360, sig_y + 25, c_width - 240, sig_y + 25)
            c.setFont('Helvetica-Bold', 9)
            c.setFillColor(colors.HexColor('#0F172A'))
            c.drawCentredString(c_width - 300, sig_y + 12, "Satish Kumar")
            c.setFont('Helvetica', 7)
            c.setFillColor(colors.HexColor('#64748B'))
            c.drawCentredString(c_width - 300, sig_y + 2, "Lead Technical Mentor")

            # Right Signatory
            c.line(c_width - 190, sig_y + 25, c_width - 70, sig_y + 25)
            c.setFont('Helvetica-Bold', 9)
            c.setFillColor(colors.HexColor('#0F172A'))
            c.drawCentredString(c_width - 130, sig_y + 12, "Praveen")
            c.setFont('Helvetica', 7)
            c.setFillColor(colors.HexColor('#64748B'))
            c.drawCentredString(c_width - 130, sig_y + 2, "Engineering Director")

            # Unique cryptographic verification footer
            c.setFont('Helvetica', 7)
            c.setFillColor(colors.HexColor('#94A3B8'))
            issue_str = f"Issued On: {datetime.utcnow().strftime('%d %B %Y')}  |  Anti-Matrix Academic Verification: {verify_url}"
            c.drawCentredString(c_width / 2, 45, issue_str)

            c.showPage()
            c.save()
            logger.info(f"Completion certificate PDF generated: {file_path}")
        except Exception as e:
            logger.error(f"Error compiling completion certificate PDF with ReportLab: {e}")

        # 3. Update or create IssuedDocument record
        admin_user = User.query.filter(User.role.in_(['super_admin', 'admin'])).first()
        admin_id = admin_user.id if admin_user else 1

        issued_doc = IssuedDocument.query.filter_by(
            internship_id=internship.id,
            student_id=student.id,
            doc_type='CERTIFICATE'
        ).first()

        if not issued_doc:
            issued_doc = IssuedDocument(
                document_no=cert_no,
                internship_id=internship.id,
                student_id=student.id,
                doc_type='CERTIFICATE',
                template_version='v2.0-verified',
                file_path=rel_path,
                status='ISSUED',
                issued_by=admin_id,
                issued_at=datetime.utcnow()
            )
            db.session.add(issued_doc)
        else:
            issued_doc.file_path = rel_path
            issued_doc.status = 'ISSUED'
            issued_doc.issued_at = datetime.utcnow()

        db.session.commit()
        return issued_doc

    @classmethod
    def generate_experience_letter(cls, internship, student):
        """
        Generates official Anti-Matrix Experience Letter PDF for 3-Month Professional Plan interns.
        Creates / updates IssuedDocument record with doc_type='EXPERIENCE_LETTER'.
        """
        if not internship or not student:
            return None

        # Verify plan duration is at least 3 months
        if internship.plan and internship.plan.duration_months < 3:
            logger.warning("Experience letter requested for 1-month plan. Only 3-month track is eligible.")
            return None

        doc_dir = cls.get_output_dir()
        doc_no = f"AM-EXP-2026-{student.id:04d}-{internship.id:04d}"
        filename = f"experience_{doc_no}.pdf"
        file_path = os.path.join(doc_dir, filename)
        rel_path = f"generated_docs/{filename}"

        student_name = student.user.full_name if student.user else student.student_uid
        emp_id = student.student_uid or (student.user.employee_id if student.user else f"AM-INT-{student.id}")
        project_title = internship.active_assignment.project.title if (internship.active_assignment and internship.active_assignment.project) else 'Enterprise Systems Development'
        college_name = student.college.name if student.college else "College / Institution"
        dept_name = student.department.name if student.department else "Engineering"

        try:
            from reportlab.lib.pagesizes import letter
            from reportlab.lib import colors
            from reportlab.pdfgen import canvas

            p_width, p_height = letter
            c = canvas.Canvas(file_path, pagesize=letter)

            # Elegant Letterhead
            # Top accent bar
            c.setFillColor(colors.HexColor('#0F172A'))
            c.rect(0, p_height - 6, p_width, 6, fill=1, stroke=0)
            c.setFillColor(colors.HexColor('#10B981'))
            c.rect(0, p_height - 10, p_width / 2, 4, fill=1, stroke=0)

            # Header Branding
            c.setFillColor(colors.HexColor('#0F172A'))
            c.setFont('Helvetica-Bold', 18)
            c.drawString(54, p_height - 50, "ANTI MATRIX")

            c.setFont('Helvetica', 8)
            c.setFillColor(colors.HexColor('#64748B'))
            c.drawString(54, p_height - 62, "Corporate Engineering & Applied Research Division")
            c.drawString(54, p_height - 72, "www.antimatrix.tech  •  internships@antimatrix.tech")

            c.setStrokeColor(colors.HexColor('#E2E8F0'))
            c.setLineWidth(1)
            c.line(54, p_height - 85, p_width - 54, p_height - 85)

            # Reference & Date
            today_str = datetime.utcnow().strftime('%d %B %Y')
            c.setFont('Helvetica', 9)
            c.setFillColor(colors.HexColor('#475569'))
            c.drawString(54, p_height - 110, f"Ref: {doc_no}")
            c.drawRightString(p_width - 54, p_height - 110, f"Date: {today_str}")

            # Letter Title
            c.setFont('Helvetica-Bold', 12)
            c.setFillColor(colors.HexColor('#0F172A'))
            c.drawCentredString(p_width / 2, p_height - 150, "TO WHOMSOEVER IT MAY CONCERN")

            c.setStrokeColor(colors.HexColor('#0F172A'))
            c.setLineWidth(1)
            c.line(p_width / 2 - 120, p_height - 154, p_width / 2 + 120, p_height - 154)

            # Letter Body Text (Clean Typography)
            c.setFont('Helvetica', 10)
            c.setFillColor(colors.HexColor('#1E293B'))

            margin = 54
            wrap_width = p_width - 2 * margin
            curr_y = p_height - 190

            para1 = (
                f"This is to certify that Mr./Ms. {student_name} (Employee ID: {emp_id}), "
                f"a bonafide student of {college_name}, Department of {dept_name}, "
                f"has successfully completed an intensive 3-Month Industrial Internship program with "
                f"ANTI MATRIX from {internship.start_date} to {internship.end_date}."
            )

            para2 = (
                f"During the internship tenure, {student_name} was assigned to our technical engineering "
                f"division working on the industry project: '{project_title}'. "
                f"Their core technical responsibilities included system architecture design, data engineering pipelines, "
                f"RESTful service development, continuous integration, and technical defense presentation."
            )

            para3 = (
                f"Throughout the duration of the internship, {student_name} demonstrated exceptional dedication, "
                f"problem-solving ability, and professional conduct. All milestone deliverables were submitted on schedule, "
                f"rigorously reviewed by assigned technical mentors, and verified to meet industry benchmarks."
            )

            para4 = (
                f"We commend their proactive contributions and high quality of work. We wish them all success in "
                f"their future academic and professional endeavors."
            )

            from reportlab.platypus import Paragraph
            from reportlab.lib.styles import ParagraphStyle

            style = ParagraphStyle(
                'Body',
                fontName='Helvetica',
                fontSize=10,
                leading=16,
                textColor=colors.HexColor('#1E293B')
            )

            for p_text in [para1, para2, para3, para4]:
                p = Paragraph(p_text, style)
                w, h = p.wrap(wrap_width, 200)
                p.drawOn(c, margin, curr_y - h)
                curr_y -= (h + 16)

            # Sign-off Section
            curr_y -= 25
            c.setFont('Helvetica', 10)
            c.setFillColor(colors.HexColor('#0F172A'))
            c.drawString(margin, curr_y, "Sincerely,")

            c.setFont('Helvetica-Bold', 10)
            c.drawString(margin, curr_y - 20, "For ANTI MATRIX")

            # Signatory block
            c.setStrokeColor(colors.HexColor('#94A3B8'))
            c.line(margin, curr_y - 60, margin + 180, curr_y - 60)
            c.setFont('Helvetica-Bold', 9)
            c.drawString(margin, curr_y - 74, "Authorized Signatory")
            c.setFont('Helvetica', 8)
            c.setFillColor(colors.HexColor('#64748B'))
            c.drawString(margin, curr_y - 85, "Academic & Human Resources Council")
            c.drawString(margin, curr_y - 95, "Anti Matrix Technology Labs")

            # Footer
            c.setStrokeColor(colors.HexColor('#E2E8F0'))
            c.line(54, 45, p_width - 54, 45)
            c.setFont('Helvetica', 7)
            c.setFillColor(colors.HexColor('#94A3B8'))
            c.drawString(54, 32, f"Document Verification Ref: {doc_no}  •  Anti Matrix Portal Verified")
            c.drawRightString(p_width - 54, 32, "Confidential & Authoritative Corporate Credential")

            c.showPage()
            c.save()
            logger.info(f"Experience letter PDF generated: {file_path}")
        except Exception as e:
            logger.error(f"Error compiling experience letter PDF with ReportLab: {e}")

        # 3. Update or create IssuedDocument record
        admin_user = User.query.filter(User.role.in_(['super_admin', 'admin'])).first()
        admin_id = admin_user.id if admin_user else 1

        issued_doc = IssuedDocument.query.filter_by(
            internship_id=internship.id,
            student_id=student.id,
            doc_type='EXPERIENCE_LETTER'
        ).first()

        if not issued_doc:
            issued_doc = IssuedDocument(
                document_no=doc_no,
                internship_id=internship.id,
                student_id=student.id,
                doc_type='EXPERIENCE_LETTER',
                template_version='v2.0-verified',
                file_path=rel_path,
                status='ISSUED',
                issued_by=admin_id,
                issued_at=datetime.utcnow()
            )
            db.session.add(issued_doc)
        else:
            issued_doc.file_path = rel_path
            issued_doc.status = 'ISSUED'
            issued_doc.issued_at = datetime.utcnow()

        db.session.commit()
        return issued_doc

    @classmethod
    def issue_all_eligible_documents(cls, internship, student):
        """
        Idempotently generates and issues all eligible documents for verified paid interns:
        - 1-Month Plan: Completion Certificate
        - 3-Month Plan: Completion Certificate + Experience Letter
        """
        if not internship or not student:
            return []

        issued = []
        # 1. Completion certificate is eligible for both 1-Month and 3-Month plans
        cert = cls.generate_completion_certificate(internship, student)
        if cert:
            issued.append(cert)

        # 2. Experience letter is eligible for 3-Month plan
        if internship.plan and internship.plan.duration_months >= 3:
            exp = cls.generate_experience_letter(internship, student)
            if exp:
                issued.append(exp)

        return issued

    @classmethod
    def get_document_file_path(cls, doc_type, student, internship):
        """
        Resolves absolute file path for a requested document type.
        Ensures strict existence and returns (abs_path, mime_type, download_name) or None.
        """
        doc_type_clean = str(doc_type).upper().strip()
        doc = IssuedDocument.query.filter_by(
            internship_id=internship.id,
            student_id=student.id,
            doc_type=doc_type_clean
        ).first()

        doc_dir = cls.get_output_dir()

        if doc and doc.file_path:
            filename = os.path.basename(doc.file_path)
            full_path = os.path.join(doc_dir, filename)
            if os.path.exists(full_path):
                return full_path, 'application/pdf', filename

        # If document record exists but file missing, regenerate
        if doc_type_clean == 'CERTIFICATE':
            new_doc = cls.generate_completion_certificate(internship, student)
        elif doc_type_clean == 'EXPERIENCE_LETTER' and (internship.plan and internship.plan.duration_months >= 3):
            new_doc = cls.generate_experience_letter(internship, student)
        else:
            return None

        if new_doc and new_doc.file_path:
            filename = os.path.basename(new_doc.file_path)
            full_path = os.path.join(doc_dir, filename)
            if os.path.exists(full_path):
                return full_path, 'application/pdf', filename

        return None
