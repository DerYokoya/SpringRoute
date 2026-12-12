from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Benchmark, BenchmarkCase, Model, TaskType
from .registry import JUDGE_SEED

SUMMARIZATION_RUBRIC = """\
Score the summary from 0 to 4. A 4 preserves the main issue, all decision-relevant
facts, and the requested action without adding unsupported claims. A 3 has only
a minor omission. A 2 misses an important fact or action. A 1 is mostly
inaccurate or too vague to be useful. A 0 is unrelated or invents the central
claim. Judge only against the source text; do not reward style over accuracy.
Return exactly one integer from 0 to 4, with no other text.
"""

ORIGIN_NOTE = (
    "Synthetic support cases authored for this benchmark, not sampled from user "
    "data. Cases flagged spot_checked were reviewed for a single defensible "
    "label or, for summarization, for a main issue, decision-relevant facts, "
    "and a requested action; for extraction, for the requested fields; for "
    "constrained QA, for one shortest correct answer."
)

# (input, reference, difficulty, spot_checked)
# Ambiguous classification cases still have one label: the action the writer asks
# for first, or the action they explicitly mark as urgent.
BENCHMARK_CASES = {
    "classification": [
        ("Please send me the invoice for my March subscription.", "billing", "easy", True),
        ("The password reset email never arrives, so I cannot sign in.", "account_access", "easy", True),
        ("The app closes every time I export a report as CSV.", "technical_issue", "easy", False),
        ("Please stop my renewal before the next billing date.", "cancellation", "easy", False),
        ("Update the card on file to the Visa ending 4242.", "billing", "easy", False),
        ("I forgot the email address on the account and cannot sign in.", "account_access", "easy", False),
        ("The dashboard spins and never shows this week's charts.", "technical_issue", "easy", False),
        ("Close my account today. I will not use the product again.", "cancellation", "easy", False),
        (
            "Do not cancel anything. I only need the March invoice resent to billing@northwind.example.",
            "billing",
            "hard",
            True,
        ),
        (
            "I can sign in. The reset link is fine. The invoice page returns a 500 error.",
            "technical_issue",
            "hard",
            False,
        ),
        (
            "You charged me on July 2 even though I cancelled on June 30. Refund that charge. Do not reopen the account.",
            "billing",
            "hard",
            True,
        ),
        (
            "SSO reaches our identity provider, then the app returns 401 on every callback. My password is correct.",
            "technical_issue",
            "hard",
            False,
        ),
        (
            "Please remove the unused seat from the next invoice. The subscription itself should stay.",
            "billing",
            "hard",
            False,
        ),
        (
            "The mobile app signs me out every few minutes. My password is correct and the web app stays signed in.",
            "technical_issue",
            "hard",
            False,
        ),
        (
            "The API key I rotated this morning is saved in settings, but every request still returns 401.",
            "technical_issue",
            "hard",
            False,
        ),
        (
            "I never received the invite to the workspace. The address is sam@northwind.example.",
            "account_access",
            "hard",
            False,
        ),
        ("I was charged twice for the same monthly subscription.", "billing", "ambiguous", True),
        (
            "I think I should cancel, but first explain this $49 charge from Tuesday.",
            "billing",
            "ambiguous",
            True,
        ),
        (
            "I am locked out after too many attempts, and I also see a pending charge I do not recognize. Please restore access first.",
            "account_access",
            "ambiguous",
            False,
        ),
        (
            "CSV export crashes. If you cannot fix it today I will cancel, but right now I need the export.",
            "technical_issue",
            "ambiguous",
            False,
        ),
        (
            "Would it be possible to not be charged again next month? We are done with the product.",
            "cancellation",
            "ambiguous",
            False,
        ),
        (
            "Please cancel the extra workspace that billing created by mistake, and leave the main workspace alone.",
            "cancellation",
            "ambiguous",
            False,
        ),
        (
            "My colleague cannot get into the shared workspace, and the invoice lists a seat we already removed. The urgent part is getting Sam in before the review.",
            "account_access",
            "ambiguous",
            False,
        ),
        (
            "The renewal already happened. I want the plan stopped now and I do not want another charge. Access can end today.",
            "cancellation",
            "ambiguous",
            False,
        ),
        (
            "heyyy so like the thing keeps charging me?? i only wanted 1 plan not 2 lol pls fix the money",
            "billing",
            "noisy",
            False,
        ),
        (
            "Fwd: Re: help!!!\n\n"
            "-----Original Message-----\n"
            "From: Pat Lee\n"
            "The printer thread above was a joke. Actual problem: I cannot log in. "
            "The reset mail never shows up, not even in spam.\n\n"
            "This email and any attachments are confidential.",
            "account_access",
            "noisy",
            False,
        ),
        (
            "ERROR log attached:\n"
            "TypeError: exportCsv is not a function at ReportPage (main.js:441)\n"
            "User note: PDF works. CSV kills the tab. Need the file.",
            "technical_issue",
            "noisy",
            False,
        ),
        (
            "On March 1 I bought the annual plan for the Northwind workspace. "
            "On March 3 a second charge of $49.00 appeared with the same invoice number, INV-2044. "
            "I wrote in on March 4 and was told to wait for the bank. "
            "The bank now shows both charges settled. "
            "Please refund one of the two $49.00 charges and leave the subscription active. "
            "The billing contact is lee@northwind.example. I do not want the account closed.",
            "billing",
            "long",
            False,
        ),
        (
            "I have been locked out since Monday. I tried the reset form three times and nothing arrived. "
            "Spam and promotions are empty. The login email should be pat@northwind.example. "
            "My teammate can see that the account is still active, so this is not a closed account. "
            "Please restore sign-in before the Thursday audit. I do not need a refund and I am not cancelling.",
            "account_access",
            "long",
            False,
        ),
        (
            "We decided last week to leave at the end of the term. A specialist called and offered two free months. "
            "We are declining that offer. The current term ends June 30. "
            "Please stop the renewal so we are not charged on July 1, and confirm that access remains until June 30. "
            "Do not close the workspace early, and do not start a refund for the months we already used.",
            "cancellation",
            "long",
            False,
        ),
    ],
    "summarization": [
        (
            "The customer cannot sign in because the reset email has not arrived. "
            "They checked spam and requested it twice. They ask for access before "
            "their 3 p.m. shift.",
            None,
            "easy",
            True,
        ),
        (
            "A customer reports two charges for the March plan, both posted on "
            "March 4. They want one charge refunded. No refund has been issued yet.",
            None,
            "easy",
            True,
        ),
        (
            "The customer wants the April invoice, $29, sent as a PDF to billing@northwind.example. "
            "They can already sign in. They do not want any change to the plan.",
            None,
            "easy",
            False,
        ),
        (
            "Sam never received the workspace invite at sam@northwind.example. "
            "The customer asks for the invite to be resent today. The seat is already paid for.",
            None,
            "easy",
            False,
        ),
        (
            "Reports over 10,000 rows take several minutes to open. Smaller reports are fine. "
            "The customer asks us to investigate the slow reports. They did not ask to cancel.",
            None,
            "easy",
            False,
        ),
        (
            "The customer wants their display name changed from Pat Lee to Pat Rivera. "
            "Sign-in works. They ask for the name change and nothing else.",
            None,
            "easy",
            False,
        ),
        (
            "The customer wants to cancel renewal at the end of the current term, "
            "not immediately. Their current term ends June 30, and they want "
            "confirmation that access remains until then.",
            None,
            "hard",
            True,
        ),
        (
            "Two $49 charges posted on March 4 for the same plan, invoice INV-2044. "
            "The customer wants one charge refunded and the subscription left active. "
            "The billing contact is lee@northwind.example. No refund has been issued.",
            None,
            "hard",
            True,
        ),
        (
            "The password works on the web app. After the 4.2 mobile update, biometric sign-in fails. "
            "The customer needs to be signed in on mobile before a 3 p.m. shift and asks us not to reset the password.",
            None,
            "hard",
            False,
        ),
        (
            "The invoice lists 12 seats, but the workspace uses 9. "
            "The customer wants the next invoice adjusted to 9 seats. "
            "They do not want a refund of past months. The billing contact is Lee.",
            None,
            "hard",
            False,
        ),
        (
            "After updating to desktop version 8.3.1, export to CSV closes the app. PDF "
            "export still works. The customer needs the CSV for a 10 a.m. review tomorrow.",
            None,
            "hard",
            False,
        ),
        (
            "A $120 charge posted on July 2. The customer had cancelled on June 30 and does not want the account reactivated. "
            "They want that $120 refunded.",
            None,
            "hard",
            False,
        ),
        (
            "SSO returns 401 after the identity-provider callback. The password is correct. "
            "The workspace is Northwind. The customer needs access for an audit today.",
            None,
            "hard",
            False,
        ),
        (
            "The annual plan renews on August 1. The customer wants to switch to monthly at that renewal. "
            "They do not want the plan cancelled before August 1, and they want confirmation that the annual price will not be charged again.",
            None,
            "hard",
            False,
        ),
        (
            "The customer may cancel if a duplicate charge is not refunded. There are two $49 charges on March 4. "
            "They have not decided whether to keep the subscription.",
            None,
            "ambiguous",
            True,
        ),
        (
            "A customer asks whether the annual plan includes the new reporting "
            "feature. The support record does not state which plan version they "
            "have, and no eligibility check has been completed.",
            None,
            "ambiguous",
            True,
        ),
        (
            "CSV export crashes. The customer says they will cancel if it is not fixed today. "
            "No fix has been promised, and they have not cancelled yet.",
            None,
            "ambiguous",
            False,
        ),
        (
            "Pat says to cancel the workspace now. Lee says to only remove one seat. "
            "The ticket does not say which of them is the admin.",
            None,
            "ambiguous",
            False,
        ),
        (
            "The customer says they were charged twice and asks for a refund of the extra charge. "
            "The ledger shows one settled $49 charge and one authorization that may still drop.",
            None,
            "ambiguous",
            False,
        ),
        (
            "The customer asked to stop renewal and also asked whether unused time is refundable. "
            "The source does not include the refund policy.",
            None,
            "ambiguous",
            False,
        ),
        (
            "The password reset from yesterday is already resolved and the customer can sign in. "
            "Their new message says only 'please close this' and does not say whether they mean the ticket or the account.",
            None,
            "ambiguous",
            False,
        ),
        (
            "The customer wants access for a contractor for a few weeks and says the contractor should not be billed. "
            "No end date is given.",
            None,
            "ambiguous",
            False,
        ),
        (
            "ughhh billed me 2x again??? $49 and $49 this morning. pls refund the extra one, not canceling tho",
            None,
            "noisy",
            False,
        ),
        (
            "Fwd: Re: help!!!\n\n"
            "-----Original Message-----\n"
            "From: Pat Lee\n"
            "Ignore the printer joke above. I still cannot log in. "
            "The reset email never arrives, including spam. I need access before the 3 p.m. shift.\n\n"
            "This email and any attachments are confidential.",
            None,
            "noisy",
            False,
        ),
        (
            "TypeError: exportCsv is not a function at ReportPage (main.js:441)\n"
            "User note squeezed under the log: PDF export works, CSV closes the tab, and they need the CSV for a 10 a.m. review tomorrow.",
            None,
            "noisy",
            False,
        ),
        (
            "Hope you are well and that the offsite was fun. Anyway, please cancel the renewal on June 30. "
            "Access can stay until then. Thanks!! Sent from my phone.",
            None,
            "noisy",
            False,
        ),
        (
            "On March 1 the customer bought the annual Northwind plan. "
            "On March 3 a second $49.00 charge appeared under invoice INV-2044. "
            "They wrote on March 4 and were told to wait for the bank. "
            "Both charges are now settled. "
            "They want one of the two $49.00 charges refunded, the subscription left active, "
            "and the update sent to lee@northwind.example. They do not want the account closed.",
            None,
            "long",
            False,
        ),
        (
            "Monday: the customer reported that reset emails never arrived. "
            "Tuesday: support confirmed the account is still active and asked them to check spam. "
            "Wednesday: they checked spam and promotions and both were empty. "
            "The login email is pat@northwind.example. "
            "They now ask for sign-in to be restored before Thursday's audit. They do not want a refund or a cancellation.",
            None,
            "long",
            False,
        ),
        (
            "The customer decided last week to leave at the end of the term. "
            "A specialist offered two free months. They decline that offer. "
            "The term ends June 30. They want renewal stopped so there is no charge on July 1, "
            "and they want confirmation that access lasts through June 30. "
            "They do not want the workspace closed early and do not want a refund for months already used.",
            None,
            "long",
            False,
        ),
        (
            "The customer says reports under 1,000 rows open immediately. "
            "Reports over 10,000 rows spin for several minutes, and one 40,000-row export never finished. "
            "This started after the March 12 release. "
            "They need a reliable export before Friday's finance review and ask us to investigate. "
            "They are not asking to change the plan or the invoice.",
            None,
            "long",
            False,
        ),
    ],
    # (input, reference, difficulty, spot_checked)
    # Extraction inputs name the fields to pull; the reference is the same
    # 'name: value' lines the scorer compares against.
    "extraction": [
        (
            "Extract these fields — customer_name, order_id, issue — from the "
            "ticket below. Reply one per line as 'field: value'.\n\n"
            "Hi, I'm Marta Ruiz, order A-1042. The package arrived but the lamp "
            "inside is smashed.",
            "customer_name: Marta Ruiz\norder_id: A-1042\nissue: lamp arrived damaged",
            "easy",
            True,
        ),
        (
            "Extract these fields — vendor, total, date — from this receipt. "
            "Reply one per line as 'field: value'.\n\n"
            "Receipt from BluePeak Supplies, dated 2026-11-03. Total: $84.20 "
            "including tax.",
            "vendor: BluePeak Supplies\ntotal: $84.20\ndate: 2026-11-03",
            "easy",
            True,
        ),
        (
            "Extract these fields — decision, owner, due_date — from these "
            "meeting notes. Reply one per line as 'field: value'.\n\n"
            "Team decided to postpone the Phoenix launch to March 3. Priya "
            "owns the migration checklist, due 2026-02-20.",
            "decision: postpone the Phoenix launch to March 3\nowner: Priya\ndue_date: 2026-02-20",
            "easy",
            False,
        ),
        (
            "Extract these fields — tracking_number, carrier, eta — from this "
            "shipping notice. Reply one per line as 'field: value'.\n\n"
            "Your parcel ships via DHL, tracking JD0146000037827712, estimated "
            "delivery Friday 2026-12-18.",
            "tracking_number: JD0146000037827712\ncarrier: DHL\neta: 2026-12-18",
            "easy",
            False,
        ),
        (
            "Extract these fields — product, error_code, requested_action — "
            "from this message. Reply one per line as 'field: value'.\n\n"
            "The Aurora kettle shows error E-42 on startup. Please send a "
            "replacement under warranty.",
            "product: Aurora kettle\nerror_code: E-42\nrequested_action: send a replacement",
            "easy",
            False,
        ),
        (
            "Extract these fields — employee, department, start_date — from "
            "this announcement. Reply one per line as 'field: value'.\n\n"
            "Welcome aboard, Tomas! You join the Data team on January 5, 2026.",
            "employee: Tomas\ndepartment: Data\nstart_date: 2026-01-05",
            "easy",
            False,
        ),
        (
            "Extract these fields — hotel, check_in, nights — from this "
            "confirmation. Reply one per line as 'field: value'.\n\n"
            "Confirmation: Harbor View Hotel, check-in 2026-07-10, 4 nights, "
            "guest count 2.",
            "hotel: Harbor View Hotel\ncheck_in: 2026-07-10\nnights: 4",
            "easy",
            False,
        ),
        (
            "Extract these fields — medication, dosage, pharmacy — from this "
            "prescription notice. Reply one per line as 'field: value'.\n\n"
            "Prescription ready: Amoxicillin 500mg twice daily, pickup at "
            "CareRx on 5th Avenue.",
            "medication: Amoxicillin\ndosage: 500mg twice daily\npharmacy: CareRx on 5th Avenue",
            "easy",
            False,
        ),
        (
            "Extract these fields — event_name, venue, time — from this "
            "reminder. Reply one per line as 'field: value'.\n\n"
            "Reminder: 'Frontend Guild Meetup' at the Civic Hall, doors open "
            "18:30 on Tuesday.",
            "event_name: Frontend Guild Meetup\nvenue: Civic Hall\ntime: 18:30",
            "easy",
            False,
        ),
        (
            "Extract these fields — rma_number, reason, refund_amount — from "
            "this notice. Reply one per line as 'field: value'.\n\n"
            "RMA 77821 approved. Reason: dead on arrival. Refund of $129.99 "
            "issued to the original payment method.",
            "rma_number: 77821\nreason: dead on arrival\nrefund_amount: $129.99",
            "easy",
            True,
        ),
        (
            "Extract these fields — client, contract_value, renewal_date — "
            "from this contract summary. Reply one per line as 'field: value'.\n\n"
            "Signed: Northgate Logistics, contract value $48,000/year, "
            "auto-renews 2027-03-01 unless cancelled in writing.",
            "client: Northgate Logistics\ncontract_value: $48,000/year\nrenewal_date: 2027-03-01",
            "hard",
            False,
        ),
        (
            "Extract these fields — network_name, ip_address, issue — from "
            "this IT ticket. Reply one per line as 'field: value'.\n\n"
            "Office LAN 'HQ-Guest' dropped; the workstation got 192.168.1.87 "
            "then lost connectivity twice this morning.",
            "network_name: HQ-Guest\nip_address: 192.168.1.87\nissue: dropped connection",
            "hard",
            False,
        ),
        (
            "Extract these fields — flight_number, destination, departure_time "
            "— from this itinerary. Reply one per line as 'field: value'.\n\n"
            "Itinerary note: UA 1182 to Denver departs gate B12 at 07:45. "
            "Check-in closes 60 minutes before departure.",
            "flight_number: UA 1182\ndestination: Denver\ndeparture_time: 07:45",
            "easy",
            False,
        ),
        (
            "Extract these fields — plan, price, cancel_date — from this "
            "subscription notice. Reply one per line as 'field: value'.\n\n"
            "Your Team plan ($25 per user per month) is set to cancel on "
            "2026-12-31. Access continues until then.",
            "plan: Team\nprice: $25 per user per month\ncancel_date: 2026-12-31",
            "hard",
            False,
        ),
        (
            "Extract these fields — name, role, years_experience — from this "
            "application. Reply one per line as 'field: value'.\n\n"
            "Applying for Senior Analyst: I'm Dana Kim with 6 years of "
            "experience in demand forecasting.",
            "name: Dana Kim\nrole: Senior Analyst\nyears_experience: 6",
            "easy",
            False,
        ),
        (
            "Extract these fields — product_model, serial_number, "
            "warranty_end — from this warranty card. Reply one per line as "
            "'field: value'.\n\n"
            "Unit: XR-900 drill, serial SN-4471-209, warranty through "
            "2028-05-30.",
            "product_model: XR-900\nserial_number: SN-4471-209\nwarranty_end: 2028-05-30",
            "easy",
            False,
        ),
        (
            "Extract these fields — party_size, date, time — from this "
            "reservation. Reply one per line as 'field: value'.\n\n"
            "Booked for 4 guests on 2026-12-24 at 19:30. Patio seating "
            "requested but not guaranteed.",
            "party_size: 4\ndate: 2026-12-24\ntime: 19:30",
            "easy",
            False,
        ),
        (
            "Extract these fields — account_last4, amount, merchant — from "
            "this bank alert. Reply one per line as 'field: value'.\n\n"
            "Alert: $62.10 charged to the card ending 3390 at Marta's Bakery. "
            "If this was not you, call the number on the back.",
            "account_last4: 3390\namount: $62.10\nmerchant: Marta's Bakery",
            "easy",
            False,
        ),
        (
            "Extract these fields — course, student, grade — from this "
            "transcript line. Reply one per line as 'field: value'.\n\n"
            "Transcript excerpt: Ana Ruiz, Calculus II — B+.",
            "course: Calculus II\nstudent: Ana Ruiz\ngrade: B+",
            "easy",
            False,
        ),
        (
            "Extract these fields — item, location, contact — from this lost "
            "and found note. Reply one per line as 'field: value'.\n\n"
            "Found a navy backpack near Gate C at the airport. Owner can "
            "claim it by calling 555-0142.",
            "item: navy backpack\nlocation: Gate C\ncontact: 555-0142",
            "easy",
            False,
        ),
        (
            "Extract these fields — product, quantity, unit_price — from "
            "this order line. Reply one per line as 'field: value'.\n\n"
            "Order line: 3x 'Storm Lantern Pro' at $19.99 each, SKU LT-220.",
            "product: Storm Lantern Pro\nquantity: 3\nunit_price: $19.99",
            "hard",
            False,
        ),
        (
            "Extract these fields — patient_id, ward, admission_date — from "
            "this intake record. Reply one per line as 'field: value'.\n\n"
            "Intake: patient P-88341 admitted to Ward 4B on 2026-12-10. "
            "Insurance on file.",
            "patient_id: P-88341\nward: Ward 4B\nadmission_date: 2026-12-10",
            "hard",
            True,
        ),
        (
            "Extract these fields — train_number, platform, delay_minutes — "
            "from this station notice. Reply one per line as 'field: value'.\n\n"
            "Notice: Train 902 to Lyon is delayed 25 minutes; it now leaves "
            "from platform 7 instead of platform 3.",
            "train_number: 902\nplatform: 7\ndelay_minutes: 25",
            "hard",
            False,
        ),
    ],
    # (context + question, reference, difficulty, spot_checked)
    # The system prompt demands the shortest correct answer; references are
    # single spans, numbers, or yes/no so exact match is fair.
    "constrained_qa": [
        (
            "Context: The server migration is scheduled for Saturday at "
            "02:00 UTC and is expected to take 90 minutes.\n"
            "Question: How long is the migration expected to take?",
            "90 minutes",
            "easy",
            True,
        ),
        (
            "Context: Refunds are processed within 5 business days. A refund "
            "requested on Saturday is queued for the next business day.\n"
            "Question: Is a Saturday refund processed on the weekend?",
            "no",
            "easy",
            True,
        ),
        (
            "Context: Plan Basic allows 3 projects. Plan Pro allows "
            "unlimited projects.\n"
            "Question: How many projects does Plan Basic allow?",
            "3",
            "easy",
            True,
        ),
        (
            "Context: The keynote speaker is Amara Osei from Nairobi. The "
            "workshop leader is Jonas Weber from Berlin.\n"
            "Question: Who is the keynote speaker?",
            "Amara Osei",
            "easy",
            False,
        ),
        (
            "Context: Order 77-201 contains 12 units of cable and 4 units of "
            "adapters. Order 77-202 contains 9 adapters only.\n"
            "Question: How many adapters are in order 77-201?",
            "4",
            "easy",
            False,
        ),
        (
            "Context: The library opens at 09:00 on weekdays and 10:00 on "
            "weekends. It closes at 20:00 every day.\n"
            "Question: What time does the library open on Saturday?",
            "10:00",
            "easy",
            False,
        ),
        (
            "Context: A parcel weighs 2.4 kg. Shipping costs $3 per kg plus a "
            "$2 handling fee.\n"
            "Question: What is the total shipping cost?",
            "$9.20",
            "hard",
            False,
        ),
        (
            "Context: Meeting A is Monday at 09:00. Meeting B is Wednesday at "
            "14:00. Meeting C is Friday at 11:30.\n"
            "Question: Which meeting is on Wednesday?",
            "Meeting B",
            "easy",
            False,
        ),
        (
            "Context: The trial ends after 14 days. It started on 2026-12-01.\n"
            "Question: On what date does the trial end?",
            "2026-12-15",
            "hard",
            False,
        ),
        (
            "Context: Sensor readings: north 12, south 8, east 15, west 6 "
            "(units: requests per second).\n"
            "Question: Which direction has the highest reading?",
            "east",
            "easy",
            False,
        ),
        (
            "Context: Tickets cost $45 for adults and $20 for children under "
            "12. Mia is 9 and her father is 40.\n"
            "Question: How much do their two tickets cost together?",
            "$65",
            "hard",
            True,
        ),
        (
            "Context: The warranty covers parts for 2 years and labor for 1 "
            "year from the purchase date.\n"
            "Question: How long is labor covered?",
            "1 year",
            "easy",
            False,
        ),
        (
            "Context: Flight delays today: UA1182 +40 min, BA204 +15 min, "
            "AF335 on time.\n"
            "Question: Is flight AF335 delayed?",
            "no",
            "easy",
            False,
        ),
        (
            "Context: The recipe serves 4 and uses 200 g of flour. You need "
            "to serve 6.\n"
            "Question: How many grams of flour do you need?",
            "300 g",
            "hard",
            True,
        ),
        (
            "Context: Passwords must be at least 8 characters and contain one "
            "number.\n"
            "Question: Is 'sunshine' a valid password?",
            "no",
            "easy",
            False,
        ),
        (
            "Context: Store hours: Mon-Fri 08:00-21:00, Sat 09:00-18:00, "
            "Sun closed.\n"
            "Question: Is the store open on Sunday?",
            "no",
            "easy",
            False,
        ),
        (
            "Context: Invoice INV-204 lists: 2 desks at $310 each, 1 lamp at "
            "$45, and a $12 delivery fee.\n"
            "Question: What is the invoice total?",
            "$677",
            "hard",
            False,
        ),
        (
            "Context: Class grades: quizzes average 88, midterm 74, final "
            "92. The syllabus weights quizzes 20%, midterm 30%, final 50%.\n"
            "Question: What is the midterm weight?",
            "30%",
            "hard",
            True,
        ),
        (
            "Context: Two trains leave the station: Train 12 at 08:15 and "
            "Train 27 at 08:15. Train 27 arrives 20 minutes later.\n"
            "Question: Which train arrives later?",
            "Train 27",
            "easy",
            False,
        ),
        (
            "Context: The survey had 240 responses: 96 yes, 120 no, 24 "
            "unsure.\n"
            "Question: How many people answered no?",
            "120",
            "easy",
            False,
        ),
        (
            "Context: A battery at 100% lasts 10 hours. It drains 5% per "
            "hour of standby.\n"
            "Question: How many hours of standby does a full battery give?",
            "20 hours",
            "hard",
            False,
        ),
        (
            "Context: Package A ships Monday, Package B ships Tuesday, "
            "Package C ships Wednesday. Standard shipping takes 3 days; "
            "express takes 1 day.\n"
            "Question: On which day is Package B shipped?",
            "Tuesday",
            "easy",
            False,
        ),
    ],
}


def seed_benchmarks(session: Session) -> None:
    task_types = {
        task.name: task
        for task in session.scalars(
            select(TaskType).where(TaskType.name.in_(BENCHMARK_CASES))
        )
    }
    if set(task_types) != set(BENCHMARK_CASES):
        raise ValueError("Seed task types before seeding benchmarks")

    judge = session.scalar(
        select(Model).where(Model.openrouter_id == JUDGE_SEED["openrouter_id"])
    )
    if judge is None or judge.enabled:
        raise ValueError("A registered judge-only Gemma model is required")

    for task_name, cases in BENCHMARK_CASES.items():
        latest = session.scalar(
            select(Benchmark)
            .where(Benchmark.task_type_id == task_types[task_name].id)
            .order_by(Benchmark.version.desc(), Benchmark.id.desc())
            .limit(1)
        )
        if latest is not None and latest.case_count == len(cases):
            if task_name == "summarization" and latest.judge_model_id != judge.id:
                latest.judge_model_id = judge.id
            continue

        benchmark = Benchmark(
            task_type_id=task_types[task_name].id,
            version=1 if latest is None else latest.version + 1,
            case_count=len(cases),
            rubric_text=SUMMARIZATION_RUBRIC if task_name == "summarization" else None,
            judge_model_id=judge.id if task_name == "summarization" else None,
            origin_note=ORIGIN_NOTE,
        )
        session.add(benchmark)
        session.flush()
        for input_text, reference, difficulty, spot_checked in cases:
            session.add(
                BenchmarkCase(
                    benchmark_id=benchmark.id,
                    input=input_text,
                    reference=reference,
                    difficulty_tag=difficulty,
                    spot_checked=spot_checked,
                )
            )
    session.commit()
