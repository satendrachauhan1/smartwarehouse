import sys,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import api.app as api
from test_auth_support import login_as_admin

class SecurityTests(unittest.TestCase):
    def setUp(self):self.client=login_as_admin(api.app.test_client())
    def token(self):
        self.client.get('/admin')
        with self.client.session_transaction() as state:return state['csrf_token']
    def test_csrf_required_and_valid_token(self):
        self.assertEqual(self.client.post('/api/notifications/read-all').status_code,400)
        token=self.token()
        with patch('api.app.notification_db') as db:
            con=db.return_value;con.execute.return_value=None;con.total_changes=0
            response=self.client.post('/api/notifications/read-all',headers={'X-CSRF-Token':token})
        self.assertEqual(response.status_code,200)
    def test_secure_session_cookie_settings(self):
        cfg=api.app.config
        self.assertTrue(cfg['SESSION_COOKIE_HTTPONLY']);self.assertEqual(cfg['SESSION_COOKIE_SAMESITE'],'Lax')
        self.assertEqual(cfg['MAX_CONTENT_LENGTH'],2*1024*1024)
    def test_report_path_traversal_is_rejected(self):
        response=self.client.get('/api/reports/%2e%2e%2fsecret/pdf')
        self.assertIn(response.status_code,(400,404));self.assertNotIn(b'C:\\Users',response.data)
    def test_sql_like_severity_input_is_rejected(self):
        response=self.client.get("/api/notifications?severity=Critical%27%20OR%201%3D1")
        self.assertEqual(response.status_code,400)
    @patch('api.app.sync_notifications')
    @patch('api.app.notification_db',side_effect=OSError('private db path'))
    def test_database_error_is_generic(self,_db,_sync):
        response=self.client.get('/api/notifications/count')
        self.assertEqual(response.status_code,500);self.assertEqual(response.get_json()['error'],'An unexpected server error occurred. Please try again.')
        self.assertNotIn(b'private db path',response.data)

if __name__=='__main__':unittest.main()
