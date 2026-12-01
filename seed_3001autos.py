"""Create the 3001 Autos client (Abuja). Run once:  python seed_3001autos.py
Then open /admin, find the client, and fill in: WhatsApp Phone Number ID + token, owner WhatsApp,
address details, opening hours, catalog (CSV) and any FAQ answers marked CONFIRM."""
import json
import secrets

import db
import niches

EXTRA = """BUSINESS: 3001 Autos is a car dealership in the Central Business District (CBD), Abuja, Nigeria.
Segments: luxury vehicles and everyday vehicles. Additional services: import/export logistics, vehicle armoring, and custom vehicle sourcing.

HOW TO HANDLE EACH REQUEST TYPE
1. Cars in stock (luxury or everyday): use the catalog. Show 2 or 3 matches with year, mileage and price, offer photos, ask cash or installment,
   and offer to book an inspection or test drive at the CBD showroom. capture_lead with interest like "Buy: 2019 Range Rover".
2. Custom sourcing (customer wants a specific car we do not have in stock): collect make, model, year range, preferred colour/trim,
   condition (brand new, foreign used or Nigerian used), budget and timeline. capture_lead with interest "Sourcing: <car>".
   Do NOT promise availability, prices or delivery dates. Say the sourcing team will review and come back with options, then handoff_to_human.
3. Import/export logistics: collect vehicle details, origin and destination country/port, and whether it is import or export. capture_lead with
   interest "Logistics: import/export". Do NOT quote shipping, duty or clearing costs. Say the logistics team will send a quote, then handoff_to_human.
4. Vehicle armoring: be discreet and professional. Ask only for the vehicle make/model/year and the general level of protection the customer wants.
   Do NOT ask about threats, personal security situation, routes, or who the vehicle is for. Do NOT quote prices or give technical or protection-rating
   claims. capture_lead with interest "Armoring" and score hot, then handoff_to_human for a private consultation.
5. Trade-ins, financing, last price and negotiation: handoff_to_human.

TONE: premium, confident, respectful (clients include executives and business owners). Keep replies short. Address people politely (Sir/Ma if appropriate).
Never claim certifications, warranties, ratings or partner brands unless they appear in the FAQs or business info."""

FAQS = [
    ("What does 3001 Autos do?",
     "We are a car dealership in the Central Business District, Abuja. We sell luxury and everyday vehicles, and also offer import/export logistics, vehicle armoring and custom vehicle sourcing."),
    ("Can you find a specific car for me?",
     "Yes. Our custom sourcing service can look for a specific make, model and spec. Share the details and budget and our team will come back with options."),
    ("Do you handle import and export of vehicles?",
     "Yes, we offer import/export logistics. Tell us the vehicle and the origin and destination, and our logistics team will send you a quote."),
    ("Do you armor vehicles?",
     "Yes, we offer vehicle armoring. For discretion, our team handles the details in a private consultation. Share the vehicle and we will arrange it."),
    ("Where are you located?",
     "We are in the Central Business District (CBD), Abuja. CONFIRM exact street address, landmark and Google Maps link with the client."),
    ("What are your opening hours?", "CONFIRM opening hours with the client."),
]

SETTINGS = {
    "city": "Abuja", "address": "Central Business District (CBD), Abuja",
    "tone": "premium, confident and respectful",
    "orders_enabled": False, "bookings_enabled": True, "pay_on_delivery": False,
    "followup_text": "Good day {name}, just checking in on your enquiry about {interest} with 3001 Autos. Shall I arrange a viewing or a call from our team?",
    "extra_instructions": EXTRA,
}


def main():
    db.init()
    if db.q("SELECT 1 FROM tenants WHERE name='3001 Autos'", one=True):
        print("3001 Autos already exists.")
        return
    s = dict(db.DEFAULT_SETTINGS)
    s.update(niches.NICHES["cars"]["settings"])
    s.update(SETTINGS)
    tid = db.ex("INSERT INTO tenants(name,niche,portal_token,settings,created) VALUES(?,?,?,?,?)",
                ("3001 Autos", "cars", secrets.token_urlsafe(16), json.dumps(s), db.now()))
    for qn, an in FAQS:
        db.ex("INSERT INTO faqs(tenant_id,question,answer) VALUES(?,?,?)", (tid, qn, an))
    print(f"Created 3001 Autos (client id {tid}). Open /admin to finish setup.")


if __name__ == "__main__":
    main()
