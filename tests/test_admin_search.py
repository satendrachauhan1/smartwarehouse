import sys,unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from api.app import app
from test_auth_support import login_as_admin

class AdminSearchTests(unittest.TestCase):
    def setUp(self):self.client=login_as_admin(app.test_client())
    def test_admin_route_has_navigation_and_existing_modules(self):
        r=self.client.get('/admin');self.assertEqual(r.status_code,200)
        html=r.get_data(as_text=True)
        for href in ('/dashboard#historical-demand','/dashboard#predictive-forecast','/dashboard#inventory-recommendations','/dashboard#warehouse-optimization','/dashboard#benchmark-history','href="/reports"'):
            self.assertIn(href,html)
    def test_analytics_dashboard_uses_admin_workspace_navigation(self):
        r=self.client.get('/dashboard#historical-demand');self.assertEqual(r.status_code,200)
        html=r.get_data(as_text=True)
        markers=('class="side" id="adminDrawer"','class="top"','/admin#customer-management')
        analytics_sections=('historical-demand','predictive-forecast','inventory-recommendations','warehouse-optimization','order-analytics','benchmark-history')
        for marker in markers:
            self.assertIn(marker,html)
        for section in analytics_sections:
            self.assertIn(f'/dashboard#{section}',html)
            self.assertIn(f'id="{section}"',html)
        self.assertNotIn('class="sidebar"',html)
        self.assertIn("document.querySelector('.side nav')",html)
        self.assertNotIn("document.querySelector('.sidebar nav')",html)
        self.assertIn("window.loadDashboardSection(key)",html)
        self.assertIn("dashboard-page-hidden",html)
    def test_workspace_header_is_shared_and_stylesheet_is_served(self):
        for path in ('/admin','/dashboard'):
            response=self.client.get(path);self.assertEqual(response.status_code,200)
            html=response.get_data(as_text=True)
            for marker in ('id="workspaceHeader"','class="top-eyebrow"','class="top-actions','/reports','/logout'):
                self.assertIn(marker,html)
            self.assertIn('/static/workspace-header.css',html)
        stylesheet=self.client.get('/static/workspace-header.css')
        self.assertEqual(stylesheet.status_code,200)
        self.assertIn(b'@media (max-width: 700px)',stylesheet.data)
        stylesheet.close()
    def test_all_admin_pages_share_the_same_shell_and_navigation(self):
        rendered=[]
        for path in ('/admin','/dashboard','/reports'):
            response=self.client.get(path);self.assertEqual(response.status_code,200)
            html=response.get_data(as_text=True)
            sidebar_start=html.index('<aside class="side" id="adminDrawer">')
            sidebar_end=html.index('</aside>',sidebar_start)+len('</aside>')
            header_start=html.index('<header class="top" id="workspaceHeader">')
            header_end=html.index('</header>',header_start)+len('</header>')
            header=html[header_start:header_end]
            title_start=header.index('<h1>')+len('<h1>')
            title_end=header.index('</h1>',title_start)
            header=header[:title_start]+'PAGE TITLE'+header[title_end:]
            rendered.append((html[sidebar_start:sidebar_end],header))
            self.assertIn('/static/admin-shell.css',html)
            self.assertNotIn('top-action--primary',header)
            self.assertIn('href="/reports"',header)
            self.assertIn('action="/logout"',header)
        self.assertEqual(rendered[0],rendered[1])
        self.assertEqual(rendered[0],rendered[2])
    def test_admin_section_navigation_avoids_native_anchor_scroll(self):
        response=self.client.get('/admin')
        self.assertEqual(response.status_code,200)
        html=response.get_data(as_text=True)
        self.assertIn("history.pushState(null,'',a.hash)",html)
        self.assertIn("window.addEventListener('popstate',render)",html)
        self.assertNotIn("else location.hash=a.hash",html)
        shell=self.client.get('/static/admin-shell.css')
        self.assertEqual(shell.status_code,200)
        css=shell.get_data(as_text=True)
        shell.close()
        self.assertIn('width: 258px;',css)
        self.assertIn('scrollbar-gutter: stable;',css)
    def test_admin_header_omits_dashboard_action_but_keeps_sidebar_modules(self):
        response=self.client.get('/admin');self.assertEqual(response.status_code,200)
        html=response.get_data(as_text=True)
        header=html.split('</header>',1)[0].split('<header',1)[1]
        self.assertNotIn('Analytics Dashboard',header)
        self.assertIn('href="/dashboard#historical-demand"',html)
    @patch('api.app.load_products',return_value=pd.DataFrame([
        {'product_id':'SKU-A','product_name':'Alpha Phone','category':'Phones','brand':'Acme'},
        {'product_id':'SKU-B','product_name':'Beta Laptop','category':'Computers','brand':'Bee'}]))
    @patch('api.app.load_inventory',return_value=pd.DataFrame([
        {'product_id':'SKU-A','store_id':'S1','date':'2026-01-01','stock_available_at_start':3,'reorder_point_units':5,'predicted_demand':4,'inventory_status':'High Risk'},
        {'product_id':'SKU-B','store_id':'S2','date':'2026-01-02','stock_available_at_start':20,'reorder_point_units':5,'predicted_demand':1,'inventory_status':'Healthy'}]))
    def test_combined_name_category_store_date_and_stock_filters(self,_inv,_products):
        r=self.client.get('/api/inventory?include_product=1&q=Alpha&category=Phones&store_id=S1&start_date=2026-01-01&end_date=2026-01-01&stock_max=5')
        self.assertEqual(r.status_code,200);d=r.get_json();self.assertEqual(d['total_records'],1);self.assertEqual(d['records'][0]['product_name'],'Alpha Phone')
    @patch('api.app.load_products',return_value=pd.DataFrame([{'product_id':'SKU-A','product_name':'Alpha Phone','category':'Phones'}]))
    @patch('api.app.load_inventory',return_value=pd.DataFrame([{'product_id':'SKU-A','store_id':'S1','date':'2026-01-01','stock_available_at_start':3,'reorder_point_units':5,'predicted_demand':4,'inventory_status':'High Risk'}]))
    def test_partial_and_exact_search_and_invalid_filters(self,_inv,_products):
        self.assertEqual(self.client.get('/api/inventory?product_name=phone').get_json()['total_records'],1)
        self.assertEqual(self.client.get('/api/inventory?category=Phones').get_json()['total_records'],1)
        self.assertEqual(self.client.get('/api/inventory?stock_min=10&stock_max=2').status_code,400)
        self.assertEqual(self.client.get('/api/inventory?demand_class=extreme').status_code,400)
        self.assertEqual(self.client.get('/api/inventory?product_name=missing').get_json()['total_records'],0)

if __name__=='__main__':unittest.main()
