#!/usr/bin/env python3
"""
SEAMLESS.AI WEBHOOK HANDLER - FIXED FOR CONTACT RESEARCH FORMAT
Railway deployment - handles individual contact objects from Seamless.ai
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
        """Load Salesforce credentials from environment variables"""
        try:
            # Railway environment variables
            self.sf_client_id = os.environ.get('SF_CLIENT_ID')
            self.sf_refresh_token = os.environ.get('SF_REFRESH_TOKEN') 
            self.sf_instance_url = os.environ.get('SF_INSTANCE_URL')
            
            if not all([self.sf_client_id, self.sf_refresh_token, self.sf_instance_url]):
                logger.warning("Missing Salesforce environment variables - using demo mode")
                self.sf_token = "DEMO_MODE"
                return
                
            # Get fresh access token
            self.refresh_salesforce_token()
            logger.info("✅ Salesforce credentials loaded from Railway environment")
            
        except Exception as e:
            logger.error(f"❌ Failed to load credentials: {e}")
            # Use demo mode for testing
            self.sf_token = "DEMO_MODE"
            self.sf_instance = "DEMO"
            
    def refresh_salesforce_token(self):
        """Get fresh Salesforce access token"""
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
            
    def is_existing_customer(self, company, email):
        """Check against known customer list"""
        known_customers = [
            'four seasons', 'ritz-carlton', 'st. regis bal harbour', 'trump',
            'fontainebleau', 'carnival', 'norwegian', 'royal caribbean',
            'celebrity cruises', 'atlantis', 'diplomat', 'marriott',
            'jw marriott miami turnberry'  # Added from agent findings
        ]
        
        if company:
            company_lower = company.lower()
            for customer in known_customers:
                if customer in company_lower:
                    return True
                    
        return False
        
    def email_exists_in_salesforce(self, email):
        """Check if email already exists in Salesforce"""
        if self.sf_token == "DEMO_MODE" or not email:
            return False
            
        try:
            # Escape single quotes in email
            escaped_email = email.replace("'", "\\'")
            query = f"SELECT Id FROM Lead WHERE Email = '{escaped_email}' LIMIT 1"
            url = f"{self.sf_instance}/services/data/v66.0/query"
            
            response = requests.get(url, headers=self.sf_headers, params={'q': query}, timeout=10)
            if response.status_code == 200:
                return response.json().get('totalSize', 0) > 0
        except Exception as e:
            logger.error(f"❌ Salesforce check failed: {e}")
        return False
        
    def save_to_salesforce(self, contact):
        """Save contact to Salesforce"""
        if self.sf_token == "DEMO_MODE":
            logger.info(f"📝 DEMO MODE: Would save {contact.get('fullName', 'Unknown')} to Salesforce")
            return "DEMO_LEAD_ID"
            
        try:
            # Handle both contactLocation and companyLocation
            contact_location = contact.get('contactLocation', {}) or {}
            company_location = contact.get('companyLocation', {}) or {}
            
            # Build lead data from Seamless.ai Contact Research format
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
            
            # Use fullName if first/last not available
            if not lead_data['FirstName'] and not lead_data['LastName']:
                full_name = contact.get('fullName', contact.get('name', ''))
                if full_name:
                    name_parts = full_name.split(' ', 1)
                    lead_data['FirstName'] = name_parts[0]
                    if len(name_parts) > 1:
                        lead_data['LastName'] = name_parts[1]
            
            # Remove empty fields
            lead_data = {k: v for k, v in lead_data.items() if v}
            
            url = f"{self.sf_instance}/services/data/v66.0/sobjects/Lead"
            response = requests.post(url, headers=self.sf_headers, json=lead_data, timeout=10)
            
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

# Initialize handler
handler = SeamlessWebhookHandler()

@app.route('/', methods=['GET'])
def health_check():
    """Health check endpoint"""
    return jsonify({
        "status": "healthy",
        "service": "Seamless.ai Railway Webhook",
        "timestamp": datetime.now().isoformat(),
        "stats": handler.stats
    })

@app.route('/seamless-webhook', methods=['POST'])
def process_webhook():
    """Process incoming Seamless.ai Contact Research webhook"""
    try:
        handler.stats['webhooks_received'] += 1
        handler.stats['last_webhook'] = datetime.now().isoformat()
        
        # Get webhook data (single contact object from Seamless.ai)
        contact = request.get_json()
        if not contact:
            logger.warning("⚠️ No JSON data received")
            return jsonify({"error": "No JSON data received"}), 400
            
        logger.info(f"📨 Contact Research webhook received: {contact.get('fullName', contact.get('name', 'Unknown'))}")
        
        # Process single contact
        result = {
            'processed': 1,
            'saved_to_salesforce': 0,
            'duplicates_skipped': 0,
            'errors': 0
        }
        
        try:
            handler.stats['contacts_processed'] += 1
            
            # Extract contact info
            name = contact.get('fullName', contact.get('name', ''))
            email = contact.get('email', contact.get('email1', ''))
            company = contact.get('company', '')
            title = contact.get('title', '')
            
            if not name or not company:
                logger.warning(f"⚠️ Skipping incomplete contact: name={name}, company={company}")
                return jsonify({"status": "success", "message": "Incomplete contact data"})
                
            # Check existing customer
            if handler.is_existing_customer(company, email):
                logger.info(f"⏭️ Skipping existing customer: {name} at {company}")
                handler.stats['duplicates_skipped'] += 1
                result['duplicates_skipped'] += 1
                return jsonify({"status": "success", "message": "Existing customer skipped"})
                
            # Check Salesforce duplicate
            if email and handler.email_exists_in_salesforce(email):
                logger.info(f"⏭️ Skipping duplicate email: {email}")
                handler.stats['duplicates_skipped'] += 1
                result['duplicates_skipped'] += 1
                return jsonify({"status": "success", "message": "Duplicate email skipped"})
                
            # Save to Salesforce
            lead_id = handler.save_to_salesforce(contact)
            if lead_id:
                handler.stats['salesforce_saves'] += 1
                result['saved_to_salesforce'] += 1
                logger.info(f"🎯 Successfully processed: {name} at {company}")
                return jsonify({"status": "success", "leadId": lead_id})
            else:
                handler.stats['errors'] += 1
                result['errors'] += 1
                return jsonify({"status": "error", "message": "Salesforce save failed"})
                
        except Exception as e:
            handler.stats['errors'] += 1
            logger.error(f"❌ Error processing contact: {e}")
            return jsonify({"status": "error", "message": str(e)}), 500
        
    except Exception as e:
        handler.stats['errors'] += 1
        logger.error(f"❌ Webhook processing failed: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/stats', methods=['GET'])
def get_stats():
    """Get webhook statistics"""
    return jsonify(handler.stats)

# Railway runs the app automatically
if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)
