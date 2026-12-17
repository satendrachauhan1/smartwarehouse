import io,json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
from flask import Response
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import api.app as api
from test_auth_support import login_as_admin

class ReportingTests(unittest.TestCase):
    def setUp(self):self.client=login_as_admin(api.app.test_client())
    def test_reports_page_and_invalid_format_type(self):
        self.assertEqual(self.client.get('/reports').status_code,200)
        self.assertEqual(self.client.get('/api/reports/nope/pdf').status_code,400)
        self.assertEqual(self.client.get('/api/reports/inventory/xlsx').status_code,400)
    @patch('api.app.export_inventory',return_value=Response('product_id,stock\nA,4\n',mimetype='text/csv'))
    def test_csv_and_pdf_valid_filtered_report(self,export):
        csv=self.client.get('/api/reports/inventory/csv?product_id=A&start_date=2026-01-01')
        self.assertEqual(csv.status_code,200);self.assertIn('product_id,stock',csv.get_data(as_text=True));export.assert_called_once()
        pdf=self.client.get('/api/reports/inventory/pdf?product_id=A')
        self.assertEqual(pdf.status_code,200);self.assertEqual(pdf.mimetype,'application/pdf');self.assertTrue(pdf.data.startswith(b'%PDF-'))
    @patch('api.app.export_inventory',return_value=Response('product_id\n',mimetype='text/csv'))
    def test_empty_csv_and_pdf(self,_export):
        self.assertIn('product_id',self.client.get('/api/reports/inventory/csv').get_data(as_text=True))
        self.assertTrue(self.client.get('/api/reports/inventory/pdf').data.startswith(b'%PDF-'))
    @patch('api.app.export_inventory')
    def test_combined_report_reads_direct_passthrough_export(self,export):
        export.return_value=Response(b'product_id,stock\nA,4\n',mimetype='text/csv',direct_passthrough=True)
        response=self.client.get('/api/reports/inventory/csv')
        self.assertEqual(response.status_code,200)
        self.assertIn('product_id,stock',response.get_data(as_text=True))

class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.db=Path(self.temp.name)/'alerts.sqlite';self.client=login_as_admin(api.app.test_client())
        self.client.get('/admin')
        with self.client.session_transaction() as state:self.csrf=state['csrf_token']
        self.db_patch=patch.object(api,'NOTIFICATION_DB',self.db);self.db_patch.start()
        self.rec_patch=patch('api.app.inventory_recommendation_response',return_value=({"recommendations":[{"product_id":"A","critical_sku":True,"stockout_risk":"High","overstock":False,"available_stock":1,"reorder_point":5,"reason":"Forecast exceeds stock."}]},None));self.rec_patch.start()
        self.sales_patch=patch('api.app.load_historical_sales',return_value=pd.DataFrame([{"date":"2026-01-01","product_id":"A","units_sold":1,"customer_demand_observed":1}]));self.sales_patch.start()
    def tearDown(self):
        self.db_patch.stop();self.rec_patch.stop();self.sales_patch.stop();self.temp.cleanup()
    def test_generated_severity_dedupe_read_and_count(self):
        first=self.client.get('/api/notifications');self.assertEqual(first.status_code,200);rows=first.get_json()['notifications']
        self.assertEqual(rows[0]['severity'],'Critical');self.assertFalse(rows[0]['is_read'])
        self.client.get('/api/notifications');self.assertEqual(len(self.client.get('/api/notifications').get_json()['notifications']),3)
        headers={'X-CSRF-Token':self.csrf};nid=rows[0]['id'];self.assertEqual(self.client.post(f'/api/notifications/{nid}/read',headers=headers).status_code,200)
        self.assertEqual(self.client.get('/api/notifications/count').get_json()['unread_count'],2)
        self.client.post('/api/notifications/read-all',headers=headers);self.assertEqual(self.client.get('/api/notifications/count').get_json()['unread_count'],0)
    def test_severity_validation_and_empty(self):
        self.assertEqual(self.client.get('/api/notifications?severity=Urgent').status_code,400)

if __name__=='__main__':unittest.main()

