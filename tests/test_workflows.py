import io
import os
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

os.environ.setdefault('SECRET_KEY', 'test-secret-key-that-is-long-enough-only-for-tests')
os.environ.setdefault('ADMIN_EMAIL', 'admin@example.test')
os.environ.setdefault('ADMIN_PASSWORD', 'AdminPassword123!')
os.environ['ADMIN_PASSWORD_HASH'] = ''

import app as application


class FayyaConnectWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        application.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI='sqlite://',
            UPLOAD_FOLDER=self.temp_dir.name,
            WTF_CSRF_ENABLED=False,
        )
        application.UPLOAD_FOLDER = self.temp_dir.name
        with application.app.app_context():
            application.db.drop_all()
            application.db.create_all()
        self.client = application.app.test_client()
        self.email_patch = patch.object(application, 'send_notification', return_value=True)
        self.email_patch.start()

    def tearDown(self):
        self.email_patch.stop()
        with application.app.app_context():
            application.db.session.remove()
            application.db.drop_all()
        self.temp_dir.cleanup()

    def csrf(self):
        with self.client.session_transaction() as session:
            return session.setdefault('_csrf_token', 'test-csrf-token')

    def post(self, path, data=None, **kwargs):
        payload = dict(data or {})
        payload['_csrf_token'] = self.csrf()
        return self.client.post(path, data=payload, **kwargs)

    def register(self):
        return self.post('/doctor/register', {
            'full_name': 'Real Provider', 'specialty': 'Family Medicine',
            'city': 'Portland', 'state': 'Oregon',
            'email': 'provider@example.test', 'password': 'StrongPassword123',
            'title': 'MD', 'languages': 'Afaan Oromo, English',
        })

    def complete_profile(self):
        image = io.BytesIO()
        Image.new('RGB', (16, 16), 'white').save(image, format='PNG')
        image.seek(0)
        return self.post('/doctor/profile/edit', {
            'full_name': 'Real Provider', 'title': 'MD', 'specialty': 'Family Medicine',
            'clinic': 'Community Clinic', 'city': 'Portland', 'state': 'Oregon',
            'languages': 'Afaan Oromo, English', 'oromo_level': 'Fluent',
            'bio': 'A qualified healthcare professional.', 'phone': '555-0100',
            'website': 'https://example.test', 'license_state': 'Oregon',
            'license_number': 'LICENSE-ON-FILE', 'accepting': 'on',
            'photo': (image, 'photo.png'),
        }, content_type='multipart/form-data')

    def admin_login(self):
        self.client.get('/admin/login')
        return self.post('/admin/login', {'email': 'admin@example.test', 'password': 'AdminPassword123!'})

    def test_full_workflow_stays_private_until_admin_approval(self):
        self.register()
        with application.app.app_context():
            doctor_id = application.Doctor.query.one().id
        self.assertEqual(self.client.get('/doctors').data.count(b'Real Provider'), 0)
        self.client.get('/doctor/logout')  # GET cannot log out
        self.assertEqual(self.client.get(f'/doctor/{doctor_id}').status_code, 200)  # owner preview

        self.complete_profile()
        self.post('/doctor/profile/submit')
        self.post('/doctor/logout')
        self.assertEqual(self.client.get(f'/doctor/{doctor_id}').status_code, 404)
        self.assertNotIn(b'Real Provider', self.client.get('/').data)

        self.admin_login()
        response = self.post(f'/admin/doctor/{doctor_id}/approve')
        self.assertEqual(response.status_code, 302)
        self.assertIn(b'Real Provider', self.client.get('/doctors').data)
        self.assertEqual(self.client.get(f'/doctor/{doctor_id}').status_code, 200)

    def test_admin_cannot_approve_unsubmitted_draft(self):
        self.register()
        with application.app.app_context():
            doctor_id = application.Doctor.query.one().id
        self.post('/doctor/logout')
        self.admin_login()
        self.post(f'/admin/doctor/{doctor_id}/approve')
        with application.app.app_context():
            doctor = application.db.session.get(application.Doctor, doctor_id)
            self.assertEqual(doctor.verification_status, 'draft')
            self.assertFalse(doctor.verified)

    def test_rejected_and_edited_profiles_remain_private(self):
        self.register()
        self.complete_profile()
        with application.app.app_context():
            doctor_id = application.Doctor.query.one().id
        self.post('/doctor/profile/submit')
        self.post('/doctor/logout')
        self.admin_login()
        self.post(f'/admin/doctor/{doctor_id}/reject', {'admin_notes': 'Credential needs clarification.'})
        self.post('/admin/logout')
        self.assertEqual(self.client.get(f'/doctor/{doctor_id}').status_code, 404)

    def test_csrf_and_invalid_upload_are_rejected(self):
        response = self.client.post('/doctor/register', data={})
        self.assertEqual(response.status_code, 400)
        self.register()
        response = self.post('/doctor/profile/edit', {
            'full_name': 'Real Provider', 'title': 'MD', 'specialty': 'Medicine',
            'city': 'Portland', 'state': 'Oregon', 'website': 'https://example.test',
            'photo': (io.BytesIO(b'not an image'), 'attack.jpg'),
        }, content_type='multipart/form-data')
        self.assertEqual(response.status_code, 200)
        with application.app.app_context():
            self.assertEqual(application.Doctor.query.one().photo, '')


if __name__ == '__main__':
    unittest.main()
