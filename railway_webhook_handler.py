#!/usr/bin/env python3
"""
SEAMLESS.AI WEBHOOK HANDLER - DUAL BUSINESS
Railway deployment - handles individual contact objects from Seamless.ai

Routes:
  /seamless-webhook  → Sharp Promo → Salesforce
  /tones-webhook     → Tones Products → Zoho CRM
  /tones-stats       → Tones webhook stats
  /stats             → Sharp Promo webhook stats
  /                  → Health check
"""

import os
import json
import requests
import logging
from datetime import datetime
from flask import Flask, request, jsonify

# Configure logging for Railway
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)


# =============================================================================
# SHARP PROMO HANDLER (Salesforce) — Shawn's original
# =============================================================================

class SeamlessWebhookHandler:
    def __init__(self):
        self.load_credentials()
        self.stats = {
            'webhooks_received': 0,
            'contacts_processed': 0,
            'salesforce_saves': 0,
            'duplicates_skipped': 0,
            'errors': 0,
            'last_webhook': None
        }
        
    def load_credentials(self):
        try:
            self.sf_client_id = os.environ.get('SF_CLIENT_ID')
            self.sf_refresh_token = os.environ.get('SF_REFRESH_TOKEN') 
            self.sf_instance_url = os.environ.get('SF_INSTANCE_URL')
            
            if not all([self.sf_client_id, self.sf_refresh_token, self.sf_instance_url]):
                logger.warning("Missing Salesforce environment variables - using demo mode")
                self.sf_token = "DEMO_MODE"
                return
                
            self.refresh_salesforce_token()
            logger.info("✅ Salesforce credentials loaded from Railway environment")
            
        except Exception as e:
            logger.error(f"❌ Failed to load credentials: {e}")
            self.sf_token = "DEMO_MODE"
            self.sf_instance = "DEMO"
            
    def refresh_salesforce_token(self):
        try:
            resp = requests.post('https://login.salesforce.com/services/oauth2/token', data={
                'grant_type': 'refresh_token',
                'client_id': self.sf_client_id,
                'refresh_token': self.sf_refresh_token
            })
            
            if resp.status_code == 200:
                token_data = resp.json()
                self.sf_token = token_data['access_token']
                self.sf_instance = self.sf_instance_url
                self.sf_headers = {
                    'Authorization': f'Bearer {self.sf_token}',
                    'Content-Type': 'application/json'
                }
                logger.info("✅ Salesforce token refreshed")
            else:
                raise Exception(f"Token refresh failed: {resp.status_code}")
                
        except Exception as e:
            logger.error(f"❌ Salesforce token refresh failed: {e}")
            self.sf_token = "DEMO_MODE"
            
    # Sharp Promo = hotels/cruise ONLY. Skip beauty/nail contacts.
    SKIP_INDUSTRIES = ['cosmetics', 'beauty', 'nail', 'salon', 'spa', 'hair care']
    
    def is_wrong_industry(self, contact):
        """Skip beauty/nail contacts — those belong to Tones/Zoho"""
        company = (contact.get('company', '') or '').lower()
        title = (contact.get('title', '') or '').lower()
        industries = [i.lower() for i in (contact.get('industries', []) or [])]
        
        beauty_keywords = ['nail', 'beauty supply', 'cosmetic', 'salon', 'hair care', 'spa supply', 'lash', 'wax']
        for kw in beauty_keywords:
            if kw in company or kw in title:
                return True
        for ind in industries:
            for skip in self.SKIP_INDUSTRIES:
                if skip in ind:
                    return True
        return False
    
    def is_existing_customer(self, company, email):
        known_customers = [
            'four seasons', 'ritz-carlton', 'st. regis bal harbour', 'trump',
            'fontainebleau', 'carnival', 'norwegian', 'royal caribbean',
            'celebrity cruises', 'atlantis', 'diplomat', 'marriott',
            'jw marriott miami turnberry'
        ]
        
        if company:
            company_lower = company.lower()
            for customer in known_customers:
                if customer in company_lower:
                    return True
        return False
        
    def _sf_request(self, method, url, retried=False, **kwargs):
        """Salesforce API call with automatic token refresh on 401."""
        kwargs.setdefault('headers', self.sf_headers)
        kwargs.setdefault('timeout', 10)
        response = requests.request(method, url, **kwargs)
        if response.status_code == 401 and not retried:
            logger.info("🔄 Salesforce token expired, refreshing...")
            self.refresh_salesforce_token()
            if self.sf_token == "DEMO_MODE":
                return response
            kwargs['headers'] = self.sf_headers
            return self._sf_request(method, url, retried=True, **kwargs)
        return response

    def email_exists_in_salesforce(self, email):
        if self.sf_token == "DEMO_MODE" or not email:
            return False
        try:
            escaped_email = email.replace("'", "\\'")
            query = f"SELECT Id FROM Lead WHERE Email = '{escaped_email}' LIMIT 1"
            url = f"{self.sf_instance}/services/data/v66.0/query"
            response = self._sf_request('GET', url, params={'q': query})
            if response.status_code == 200:
                return response.json().get('totalSize', 0) > 0
        except Exception as e:
            logger.error(f"❌ Salesforce check failed: {e}")
        return False
        
    def save_to_salesforce(self, contact):
        if self.sf_token == "DEMO_MODE":
            logger.info(f"📝 DEMO MODE: Would save {contact.get('fullName', 'Unknown')} to Salesforce")
            return "DEMO_LEAD_ID"
            
        try:
            contact_location = contact.get('contactLocation', {}) or {}
            company_location = contact.get('companyLocation', {}) or {}
            
            lead_data = {
                'FirstName': contact.get('firstName', ''),
                'LastName': contact.get('lastName', ''),
                'Email': contact.get('email', contact.get('email1', '')),
                'Company': contact.get('company', ''),
                'Title': contact.get('title', ''),
                'Phone': contact.get('phone', contact.get('contactPhone1', '')),
                'City': contact_location.get('city', company_location.get('city', '')),
                'State': contact_location.get('state', company_location.get('state', '')),
                'Country': contact_location.get('country', company_location.get('country', '')),
                'LeadSource': 'Seamless.ai Contact Research',
                'Description': f"Found via Seamless.ai automated search. LinkedIn: {contact.get('lIProfileUrl', 'N/A')}",
                'Status': 'Open - Not Contacted'
            }
            
            if not lead_data['FirstName'] and not lead_data['LastName']:
                full_name = contact.get('fullName', contact.get('name', ''))
                if full_name:
                    name_parts = full_name.split(' ', 1)
                    lead_data['FirstName'] = name_parts[0]
                    if len(name_parts) > 1:
                        lead_data['LastName'] = name_parts[1]
            
            lead_data = {k: v for k, v in lead_data.items() if v}
            
            url = f"{self.sf_instance}/services/data/v66.0/sobjects/Lead"
            response = self._sf_request('POST', url, json=lead_data)
            
            if response.status_code == 201:
                lead_id = response.json()['id']
                logger.info(f"✅ Saved to Salesforce: {lead_data.get('FirstName', '')} {lead_data.get('LastName', '')} at {lead_data.get('Company', '')}")
                return lead_id
            else:
                logger.error(f"❌ Salesforce save failed: {response.status_code} - {response.text}")
                return None
        except Exception as e:
            logger.error(f"❌ Salesforce save error: {e}")
            return None


# =============================================================================
# TONES HANDLER (Zoho CRM) — Valentine's addition
# =============================================================================

class TonesZohoHandler:
    """Handles Seamless.ai webhook for Tones Products → Zoho CRM"""
    
    def __init__(self):
        self.zoho_token = None
        self.zoho_headers = {}
        self.stats = {
            'webhooks_received': 0,
            'contacts_processed': 0,
            'zoho_saves': 0,
            'duplicates_skipped': 0,
            'errors': 0,
            'last_webhook': None
        }
        self.refresh_zoho_token()
    
    def refresh_zoho_token(self):
        client_id = os.environ.get('ZOHO_CLIENT_ID')
        client_secret = os.environ.get('ZOHO_CLIENT_SECRET')
        refresh_token = os.environ.get('ZOHO_REFRESH_TOKEN')
        
        if not all([client_id, client_secret, refresh_token]):
            logger.warning("⚠️ Missing Zoho env vars — Tones webhook in demo mode")
            self.zoho_token = None
            return
            
        try:
            resp = requests.post('https://accounts.zoho.com/oauth/v2/token', data={
                'refresh_token': refresh_token,
                'client_id': client_id,
                'client_secret': client_secret,
                'grant_type': 'refresh_token'
            })
            if resp.status_code == 200 and 'access_token' in resp.json():
                self.zoho_token = resp.json()['access_token']
                self.zoho_headers = {
                    'Authorization': f'Bearer {self.zoho_token}',
                    'Content-Type': 'application/json'
                }
                logger.info("✅ Zoho CRM connected (Tones)")
            else:
                logger.error(f"❌ Zoho auth failed: {resp.text[:200]}")
                self.zoho_token = None
        except Exception as e:
            logger.error(f"❌ Zoho auth error: {e}")
            self.zoho_token = None
    
    # Tones = beauty/nail ONLY. Skip hotel/cruise contacts.
    def is_wrong_industry(self, contact):
        """Skip hotel/cruise contacts — those belong to Sharp Promo/Salesforce"""
        company = (contact.get('company', '') or '').lower()
        title = (contact.get('title', '') or '').lower()
        industries = [i.lower() for i in (contact.get('industries', []) or [])]
        
        hotel_keywords = ['hotel', 'resort', 'hospitality', 'cruise', 'marriott', 'hilton',
            'hyatt', 'ihg', 'intercontinental', 'westin', 'sheraton', 'four seasons',
            'ritz-carlton', 'carnival', 'norwegian', 'royal caribbean', 'celebrity cruises',
            'wyndham', 'radisson', 'best western', 'holiday inn', 'aloft', 'moxy',
            'fontainebleau', 'trump hotel', 'st. regis', 'w hotel']
        for kw in hotel_keywords:
            if kw in company or kw in title:
                return True
        for ind in industries:
            if any(h in ind for h in ['hospitality', 'hotel', 'cruise', 'travel', 'lodging']):
                return True
        return False
    
    def _zoho_request(self, method, url, retried=False, **kwargs):
        """Zoho API call with automatic token refresh on 401."""
        kwargs.setdefault('headers', self.zoho_headers)
        kwargs.setdefault('timeout', 10)
        response = requests.request(method, url, **kwargs)
        if response.status_code == 401 and not retried:
            logger.info("🔄 Zoho token expired, refreshing...")
            self.refresh_zoho_token()
            if not self.zoho_token:
                return response
            kwargs['headers'] = self.zoho_headers
            return self._zoho_request(method, url, retried=True, **kwargs)
        return response

    def check_zoho_duplicate(self, company, email):
        if not self.zoho_token:
            return False
        try:
            r = self._zoho_request('GET', 'https://www.zohoapis.com/crm/v2/Leads/search',
                params={'criteria': f'(Company:equals:{company})'})
            if r.status_code == 200 and r.text and r.json().get('data'):
                return True
        except:
            pass
        if email:
            try:
                r = self._zoho_request('GET', 'https://www.zohoapis.com/crm/v2/Leads/search',
                    params={'criteria': f'(Email:equals:{email})'})
                if r.status_code == 200 and r.text and r.json().get('data'):
                    return True
            except:
                pass
        return False
    
    def save_to_zoho(self, contact):
        if not self.zoho_token:
            self.refresh_zoho_token()
        if not self.zoho_token:
            logger.error("❌ No Zoho token — cannot save")
            return None
            
        full_name = contact.get('fullName', contact.get('name', ''))
        name_parts = full_name.split(' ', 1) if full_name else ['Contact', 'Unknown']
        first_name = name_parts[0]
        last_name = name_parts[1] if len(name_parts) > 1 else name_parts[0]
        
        company = contact.get('company', 'Unknown')
        email = contact.get('email', contact.get('email1', ''))
        phone = contact.get('phone', contact.get('contactPhone1', ''))
        title = contact.get('title', '')
        
        contact_loc = contact.get('contactLocation', {}) or {}
        company_loc = contact.get('companyLocation', {}) or {}
        city = contact_loc.get('city', company_loc.get('city', ''))
        state = contact_loc.get('state', company_loc.get('state', ''))
        country = contact_loc.get('country', company_loc.get('country', 'United States'))
        linkedin = contact.get('lIProfileUrl', '')
        domain = contact.get('domain', '')
        
        lead_data = {
            'Company': company,
            'First_Name': first_name,
            'Last_Name': last_name,
            'Email': email,
            'Phone': phone,
            'Designation': title,
            'City': city,
            'State': state,
            'Country': country,
            'Website': domain,
            'Lead_Status': 'Not Contacted',
            'Lead_Source': 'Cold Call',
            'Business_Type': 'Beauty Supply',
            'Description': f'Seamless.ai enriched {datetime.now().strftime("%Y-%m-%d")}. Title: {title}. LinkedIn: {linkedin}',
        }
        lead_data = {k: v for k, v in lead_data.items() if v}
        
        try:
            r = self._zoho_request('POST', 'https://www.zohoapis.com/crm/v2/Leads',
                json={'data': [lead_data]})
            if r.status_code in [200, 201] and 'SUCCESS' in r.text:
                lead_id = r.json()['data'][0]['details']['id']
                logger.info(f"✅ Zoho: {full_name} at {company} → {lead_id}")
                return lead_id
            else:
                logger.error(f"❌ Zoho save failed: {r.text[:150]}")
                return None
        except Exception as e:
            logger.error(f"❌ Zoho error: {e}")
            return None


# =============================================================================
# INITIALIZE HANDLERS
# =============================================================================

handler = SeamlessWebhookHandler()
tones_handler = TonesZohoHandler()


# =============================================================================
# ROUTES
# =============================================================================

@app.route('/', methods=['GET'])
def health_check():
    return jsonify({
        "status": "healthy",
        "service": "Seamless.ai Dual Webhook (Sharp Promo + Tones)",
        "timestamp": datetime.now().isoformat(),
        "sharp_stats": handler.stats,
        "tones_stats": tones_handler.stats
    })


# --- SHARP PROMO ROUTES ---

@app.route('/seamless-webhook', methods=['POST'])
def process_webhook():
    """Sharp Promo → Salesforce"""
    try:
        handler.stats['webhooks_received'] += 1
        handler.stats['last_webhook'] = datetime.now().isoformat()
        
        contact = request.get_json()
        if not contact:
            return jsonify({"error": "No JSON data received"}), 400
            
        logger.info(f"📨 Sharp webhook: {contact.get('fullName', contact.get('name', 'Unknown'))}")
        handler.stats['contacts_processed'] += 1
        
        name = contact.get('fullName', contact.get('name', ''))
        email = contact.get('email', contact.get('email1', ''))
        company = contact.get('company', '')
        
        if not name or not company:
            return jsonify({"status": "skip", "reason": "incomplete"})
        
        # Industry filter: skip beauty/nail contacts (those go to Tones/Zoho)
        if handler.is_wrong_industry(contact):
            logger.info(f"⏭️ Sharp skip (beauty/nail): {name} at {company}")
            handler.stats['duplicates_skipped'] += 1
            return jsonify({"status": "skip", "reason": "wrong_industry_beauty"})
            
        if handler.is_existing_customer(company, email):
            handler.stats['duplicates_skipped'] += 1
            return jsonify({"status": "skip", "reason": "existing_customer"})
            
        if email and handler.email_exists_in_salesforce(email):
            handler.stats['duplicates_skipped'] += 1
            return jsonify({"status": "skip", "reason": "duplicate"})
            
        lead_id = handler.save_to_salesforce(contact)
        if lead_id:
            handler.stats['salesforce_saves'] += 1
            return jsonify({"status": "success", "leadId": lead_id})
        else:
            handler.stats['errors'] += 1
            return jsonify({"status": "error"}), 500
            
    except Exception as e:
        handler.stats['errors'] += 1
        logger.error(f"❌ Sharp webhook error: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/stats', methods=['GET'])
def get_stats():
    return jsonify(handler.stats)


# --- TONES ROUTES ---

@app.route('/tones-webhook', methods=['POST'])
def process_tones_webhook():
    """Tones Products → Zoho CRM"""
    try:
        tones_handler.stats['webhooks_received'] += 1
        tones_handler.stats['last_webhook'] = datetime.now().isoformat()
        
        contact = request.get_json()
        if not contact:
            return jsonify({"error": "No JSON data"}), 400
        
        name = contact.get('fullName', contact.get('name', ''))
        email = contact.get('email', contact.get('email1', ''))
        company = contact.get('company', '')
        
        logger.info(f"📨 Tones webhook: {name} at {company}")
        tones_handler.stats['contacts_processed'] += 1
        
        if not name or not company:
            return jsonify({"status": "skip", "reason": "incomplete"})
        
        # Industry filter: skip hotel/cruise contacts (those go to Sharp/Salesforce)
        if tones_handler.is_wrong_industry(contact):
            logger.info(f"⏭️ Tones skip (hotel/cruise): {name} at {company}")
            tones_handler.stats['duplicates_skipped'] += 1
            return jsonify({"status": "skip", "reason": "wrong_industry_hotel"})
        
        if tones_handler.check_zoho_duplicate(company, email):
            tones_handler.stats['duplicates_skipped'] += 1
            logger.info(f"⏭️ Tones dupe: {company}")
            return jsonify({"status": "skip", "reason": "duplicate"})
        
        lead_id = tones_handler.save_to_zoho(contact)
        if lead_id:
            tones_handler.stats['zoho_saves'] += 1
            return jsonify({"status": "success", "leadId": lead_id})
        else:
            tones_handler.stats['errors'] += 1
            return jsonify({"status": "error"}), 500
            
    except Exception as e:
        tones_handler.stats['errors'] += 1
        logger.error(f"❌ Tones webhook error: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/tones-stats', methods=['GET'])
def tones_stats():
    return jsonify(tones_handler.stats)


# Railway runs the app automatically
if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)
