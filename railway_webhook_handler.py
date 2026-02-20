#!/usr/bin/env python3
"""
SEAMLESS.AI WEBHOOK HANDLER - RAILWAY DEPLOYMENT
Optimized for Railway cloud platform (FREE TIER)
"""

import os
import json
import sqlite3
import requests
import logging
from datetime import datetime
from flask import Flask, request, jsonify

# Configure logging for Railway
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)

class RailwayWebhookHandler:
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
                raise Exception("Missing Salesforce environment variables")
                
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
            else:
                raise Exception(f"Token refresh failed: {resp.status_code}")
                
        except Exception as e:
            logger.error(f"❌ Salesforce token refresh failed: {e}")
            
    def is_existing_customer(self, company, email):
        """Check against in-memory customer list (Railway doesn't have SQLite file)"""
        # For Railway, we'll use a simplified check
        # In production, you'd have the customer data in environment variables or external DB
        
        known_customers = [
            'four seasons', 'ritz-carlton', 'st. regis bal harbour', 'trump',
            'fontainebleau', 'carnival', 'norwegian', 'royal caribbean',
            'celebrity cruises', 'atlantis', 'diplomat'
        ]
        
        company_lower = company.lower()
        for customer in known_customers:
            if customer in company_lower:
                return True
                
        return False
        
    def email_exists_in_salesforce(self, email):
        """Check if email already exists in Salesforce"""
        if self.sf_token == "DEMO_MODE":
            return False
            
        try:
            query = f"SELECT Id FROM Lead WHERE Email = '{email}' LIMIT 1"
            url = f"{self.sf_instance}/services/data/v66.0/query"
            
            response = requests.get(url, headers=self.sf_headers, params={'q': query}, timeout=10)
            if response.status_code == 200:
                return response.json().get('totalSize', 0) > 0
        except:
            pass
        return False
        
    def save_to_salesforce(self, contact):
        """Save contact to Salesforce"""
        if self.sf_token == "DEMO_MODE":
            logger.info(f"📝 DEMO MODE: Would save {contact.get('fullName')} to Salesforce")
            return "DEMO_LEAD_ID"
            
        try:
            location = contact.get('location', {}) if contact.get('location') else {}
            
            lead_data = {
                'FirstName': contact.get('firstName', ''),
                'LastName': contact.get('lastName', ''),
                'Email': contact.get('email', ''),
                'Company': contact.get('company', ''),
                'Title': contact.get('jobTitle', ''),
                'Phone': contact.get('phone', ''),
                'City': location.get('city', '') if location else '',
                'State': location.get('state', '') if location else '',
                'Country': location.get('country', '') if location else '',
                'LeadSource': 'Seamless.ai Railway Webhook',
                'Description': f"Found via Seamless.ai cloud webhook. LinkedIn: {contact.get('linkedinUrl', 'N/A')}",
                'Status': 'Open - Not Contacted'
            }
            
            # Remove empty fields
            lead_data = {k: v for k, v in lead_data.items() if v}
            
            url = f"{self.sf_instance}/services/data/v66.0/sobjects/Lead"
            response = requests.post(url, headers=self.sf_headers, json=lead_data, timeout=10)
            
            if response.status_code == 201:
                return response.json()['id']
            else:
                logger.error(f"❌ Salesforce save failed: {response.status_code}")
                return None
                
        except Exception as e:
            logger.error(f"❌ Salesforce save error: {e}")
            return None

# Initialize handler
handler = RailwayWebhookHandler()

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
    """Process incoming Seamless.ai webhook"""
    try:
        handler.stats['webhooks_received'] += 1
        handler.stats['last_webhook'] = datetime.now().isoformat()
        
        data = request.get_json()
        if not data:
            return jsonify({"error": "No JSON data received"}), 400
            
        logger.info(f"📨 Webhook received: {len(data.get('contacts', []))} contacts")
        
        results = {
            'processed': 0,
            'saved_to_salesforce': 0,
            'duplicates_skipped': 0,
            'errors': 0,
            'new_contacts': []
        }
        
        # Process contacts
        for contact in data.get('contacts', []):
            try:
                handler.stats['contacts_processed'] += 1
                results['processed'] += 1
                
                name = contact.get('fullName', '')
                email = contact.get('email', '')
                company = contact.get('company', '')
                title = contact.get('jobTitle', '')
                
                if not name or not company or not title:
                    continue
                    
                # Check existing customer
                if handler.is_existing_customer(company, email):
                    logger.info(f"⏭️ Skipping existing customer: {name} at {company}")
                    handler.stats['duplicates_skipped'] += 1
                    results['duplicates_skipped'] += 1
                    continue
                    
                # Check Salesforce duplicate
                if email and handler.email_exists_in_salesforce(email):
                    logger.info(f"⏭️ Skipping duplicate email: {email}")
                    handler.stats['duplicates_skipped'] += 1
                    results['duplicates_skipped'] += 1
                    continue
                    
                # Save to Salesforce
                lead_id = handler.save_to_salesforce(contact)
                if lead_id:
                    logger.info(f"✅ Saved: {name} - {company}")
                    handler.stats['salesforce_saves'] += 1
                    results['saved_to_salesforce'] += 1
                    
                    location = contact.get('location', {})
                    results['new_contacts'].append({
                        'name': name,
                        'company': company,
                        'title': title,
                        'email': email,
                        'city': location.get('city', '') if location else '',
                        'state': location.get('state', '') if location else ''
                    })
                    
            except Exception as e:
                logger.error(f"❌ Error processing contact: {e}")
                handler.stats['errors'] += 1
                results['errors'] += 1
                
        # Log summary
        logger.info(f"🎯 Webhook processed: {results['saved_to_salesforce']} new leads, {results['duplicates_skipped']} duplicates")
        
        return jsonify({
            "status": "success",
            "processed": results['processed'],
            "saved": results['saved_to_salesforce'],
            "skipped": results['duplicates_skipped']
        })
        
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