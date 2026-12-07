import unittest
from app import create_app, db
from app.models import User, Student


class ProfileDropdownNavigationTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.client = self.app.test_client()
        self.app_context = self.app.app_context()
        self.app_context.push()

        # Find or use existing student and admin
        self.student = Student.query.first()
        self.admin = User.query.filter_by(role='admin').first() or User.query.filter_by(role='super_admin').first()

    def tearDown(self):
        self.app_context.pop()

    def login_student(self):
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.student.user_id)
            sess['auth_realm'] = 'employee'

    def login_admin(self):
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.admin.id)
            sess['auth_realm'] = 'admin'

    def test_student_dashboard_has_profile_dropdown(self):
        self.login_student()
        response = self.client.get('/dashboard')
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)

        # 1. Profile dropdown container & trigger
        self.assertIn('id="profileDropdownContainer"', html)
        self.assertIn('id="profileDropdownTrigger"', html)
        self.assertIn('aria-haspopup="true"', html)
        self.assertIn('aria-expanded="false"', html)

        # 2. Student identity in header & dropdown
        self.assertIn(self.student.user.full_name, html)
        expected_uid = self.student.student_uid or self.student.user.employee_id
        self.assertIn(expected_uid, html)

        # 3. My Profile link pointing to /profile
        self.assertIn('href="/profile"', html)
        self.assertIn('id="dropdownProfileLink"', html)
        self.assertIn('My Profile', html)

        # 4. Theme / Appearance toggle inside dropdown
        self.assertIn('id="dropdownThemeToggle"', html)
        self.assertIn('theme-toggle-btn', html)
        self.assertIn('Appearance', html)

        # 5. Distinguishable Sign Out option inside dropdown
        self.assertIn('href="/logout"', html)
        self.assertIn('id="dropdownLogoutLink"', html)
        self.assertIn('dropdown-logout-item', html)
        self.assertIn('Sign Out', html)

        # 6. Legacy standalone header controls are removed from student topbar
        topbar_section = html.split('<header class="portal-topbar">')[1].split('</header>')[0]
        self.assertNotIn(f'ID: {expected_uid}', topbar_section)
        self.assertNotIn('class="btn btn-secondary btn-sm" title="Sign Out"', topbar_section)
        # Only one theme-toggle-btn (the one inside the dropdown menu)
        self.assertEqual(topbar_section.count('theme-toggle-btn'), 1)

        # 7. Left sidebar keeps only Dashboard, Weekly Progress, and Submissions
        sidebar_nav = html.split('<ul class="sidebar-nav">')[1].split('</ul>')[0]
        self.assertIn('Dashboard', sidebar_nav)
        self.assertIn('Weekly Progress', sidebar_nav)
        self.assertIn('Submissions', sidebar_nav)
        self.assertEqual(sidebar_nav.count('class="nav-item-link'), 3)
        self.assertNotIn('My Profile', sidebar_nav)
        self.assertNotIn('Logout', sidebar_nav)
        self.assertNotIn('href="/profile"', sidebar_nav)
        self.assertNotIn('href="/logout"', sidebar_nav)

    def test_logout_from_dropdown_clears_session(self):
        self.login_student()
        # Verify dashboard is accessible before logout
        res = self.client.get('/dashboard')
        self.assertEqual(res.status_code, 200)

        # Follow backend /logout endpoint
        logout_res = self.client.get('/logout', follow_redirects=False)
        self.assertIn(logout_res.status_code, (302, 303))

        # Verify protected routes are no longer accessible
        after_res = self.client.get('/dashboard', follow_redirects=False)
        self.assertEqual(after_res.status_code, 302)
        self.assertIn('/login', after_res.location)

    def test_student_profile_page_preserves_enrollment_details(self):
        self.login_student()
        response = self.client.get('/profile')
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)

        # Profile heading and official internship info preserved
        self.assertIn('Intern Profile & Enrollment Details', html)
        self.assertIn('OFFICIAL INTERNSHIP INFORMATION', html)
        self.assertIn(self.student.user.full_name, html)
        self.assertIn(self.student.user.email, html)
        self.assertIn(self.student.degree, html)
        self.assertIn(self.student.roll_number, html)

        # Profile page also contains the profile dropdown
        self.assertIn('id="profileDropdownContainer"', html)
        self.assertIn('id="profileDropdownTrigger"', html)

    def test_admin_dashboard_navigation_unaffected(self):
        self.login_admin()
        response = self.client.get('/admin/dashboard')
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)

        # Admin should NOT have the student profile dropdown
        self.assertNotIn('id="profileDropdownContainer"', html)
        self.assertNotIn('id="profileDropdownTrigger"', html)
        # Admin retains its own navigation
        self.assertIn('ADMIN', html)
        self.assertIn('Sign Out', html)

    def test_all_student_routes_render_profile_dropdown(self):
        self.login_student()
        routes = ['/dashboard', '/weekly-progress', '/submissions', '/documents', '/meetings', '/notifications', '/profile']
        for route in routes:
            response = self.client.get(route)
            self.assertEqual(response.status_code, 200, f'Route {route} failed with {response.status_code}')
            html = response.get_data(as_text=True)
            self.assertIn('id="profileDropdownContainer"', html, f'Route {route} missing profile dropdown container')
            self.assertIn('id="profileDropdownTrigger"', html, f'Route {route} missing profile dropdown trigger')
            self.assertIn('id="dropdownProfileLink"', html, f'Route {route} missing profile link in dropdown')
            self.assertIn('id="dropdownThemeToggle"', html, f'Route {route} missing theme toggle in dropdown')
            self.assertIn('id="dropdownLogoutLink"', html, f'Route {route} missing logout link in dropdown')
            sidebar_nav = html.split('<ul class="sidebar-nav">')[1].split('</ul>')[0]
            self.assertEqual(sidebar_nav.count('class="nav-item-link'), 3, f'Route {route} expected 3 sidebar links')
            self.assertNotIn('My Profile', sidebar_nav, f'Route {route} still has My Profile in sidebar')
            self.assertNotIn('Logout', sidebar_nav, f'Route {route} still has Logout in sidebar')


if __name__ == '__main__':
    unittest.main()
