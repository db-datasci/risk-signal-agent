"""The data dictionary's controlled vocabularies: risk event types and Form 8-K items.

This module is the single standard for both lists. ``docs/data-dictionary.md`` is
generated from it (``python scripts/build_data_dictionary.py``); a test fails when
the two drift apart.

- ``EventType``: the risk event taxonomy, ``<category>.<subtype>``, each code with a
  definition in ``EVENT_TYPE_DEFINITIONS``. The model can only choose from it; new
  codes are added here in a reviewed change, usually after reviewing ``other.other``.
- ``ItemNumber`` / ``ITEMS``: every item of SEC Form 8-K with its official title, as
  printed in the form (OMB 3235-0060, approval expiring 2027-11-30). ``ITEMS`` also
  records how often each item discloses a risk event and the codes it usually maps
  to. For most items that mapping is guidance only (Items 7.01 and 8.01 can carry
  any risk event). For ``risk`` items it is a closed list and for ``never`` items
  (9.01) no event is expected: ``expected_event_types`` returns those sets, and a
  stored extraction flags any event outside them for review.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Literal

# ------------------------------------------------------------- risk event types


class EventCategory(str, Enum):
    """Top level of the taxonomy."""

    LEADERSHIP = "leadership"
    CYBERSECURITY = "cybersecurity"
    FINANCIAL_REPORTING = "financial_reporting"
    LEGAL_REGULATORY = "legal_regulatory"
    FINANCIAL_DISTRESS = "financial_distress"
    CORPORATE_TRANSACTION = "corporate_transaction"
    GOVERNANCE = "governance"
    OPERATIONAL = "operational"
    OTHER = "other"


class EventType(str, Enum):
    """Leaf of the taxonomy: ``<category>.<subtype>``."""

    EXECUTIVE_DEPARTURE = "leadership.executive_departure"
    DIRECTOR_DEPARTURE = "leadership.director_departure"
    RANSOMWARE = "cybersecurity.ransomware"
    DATA_BREACH = "cybersecurity.data_breach"
    UNAUTHORIZED_ACCESS = "cybersecurity.unauthorized_access"
    CYBER_SERVICE_DISRUPTION = "cybersecurity.service_disruption"
    CYBER_OTHER = "cybersecurity.other"
    RESTATEMENT = "financial_reporting.restatement"
    MATERIAL_WEAKNESS = "financial_reporting.material_weakness"
    AUDITOR_CHANGE = "financial_reporting.auditor_change"
    ADVERSE_RESULTS = "financial_reporting.adverse_results"
    GUIDANCE_CUT = "financial_reporting.guidance_cut"
    LITIGATION = "legal_regulatory.litigation"
    REGULATORY_ACTION = "legal_regulatory.regulatory_action"
    INVESTIGATION = "legal_regulatory.investigation"
    SETTLEMENT = "legal_regulatory.settlement"
    DEBT_DEFAULT = "financial_distress.debt_default"
    COVENANT_BREACH = "financial_distress.covenant_breach"
    CREDIT_DOWNGRADE = "financial_distress.credit_downgrade"
    GOING_CONCERN = "financial_distress.going_concern"
    DELISTING = "financial_distress.delisting"
    AGREEMENT_TERMINATION = "corporate_transaction.agreement_termination"
    FAILED_TRANSACTION = "corporate_transaction.failed_transaction"
    CHANGE_IN_CONTROL = "governance.change_in_control"
    SHAREHOLDER_ACTIVISM = "governance.shareholder_activism"
    ADVERSE_RIGHTS_CHANGE = "governance.adverse_rights_change"
    ETHICS_WAIVER = "governance.ethics_waiver"
    RESTRUCTURING = "operational.restructuring"
    IMPAIRMENT = "operational.impairment"
    BANKRUPTCY = "operational.bankruptcy"
    SERVICE_OUTAGE = "operational.service_outage"
    SUPPLY_CHAIN_DISRUPTION = "operational.supply_chain_disruption"
    PRODUCT_RECALL = "operational.product_recall"
    CUSTOMER_LOSS = "operational.customer_loss"
    LABOR_ACTION = "operational.labor_action"
    FACILITY_INCIDENT = "operational.facility_incident"
    OTHER = "other.other"

    @property
    def category(self) -> EventCategory:
        return EventCategory(self.value.split(".", 1)[0])

    @property
    def subtype(self) -> str:
        return self.value.split(".", 1)[1]


EVENT_TYPE_DEFINITIONS: dict[EventType, str] = {
    EventType.EXECUTIVE_DEPARTURE: "An executive officer resigns, retires, is terminated or is removed, outside a "
    "planned succession.",
    EventType.DIRECTOR_DEPARTURE: "A director resigns, is removed or declines to stand for re-election, outside a "
    "planned succession.",
    EventType.RANSOMWARE: "Attackers encrypt or lock company systems or data and demand payment.",
    EventType.DATA_BREACH: "Company, customer or employee data is stolen or exposed.",
    EventType.UNAUTHORIZED_ACCESS: "An outsider or insider gains access to systems without authorisation, with no "
    "confirmed data loss or encryption.",
    EventType.CYBER_SERVICE_DISRUPTION: "A cyber attack (e.g. denial of service) disrupts systems or services.",
    EventType.CYBER_OTHER: "A material cybersecurity incident that fits no other cybersecurity code.",
    EventType.RESTATEMENT: "Previously issued financial statements can no longer be relied on and will be restated.",
    EventType.MATERIAL_WEAKNESS: "A material weakness in internal control over financial reporting is identified.",
    EventType.AUDITOR_CHANGE: "The certifying accountant resigns, is dismissed or declines re-appointment.",
    EventType.ADVERSE_RESULTS: "Reported results show a loss, a sharp decline or a miss against prior expectations.",
    EventType.GUIDANCE_CUT: "The company lowers or withdraws its financial outlook.",
    EventType.LITIGATION: "A lawsuit or arbitration is filed against the company, or a ruling goes against it.",
    EventType.REGULATORY_ACTION: "A regulator imposes an order, fine, sanction, consent decree or license action.",
    EventType.INVESTIGATION: "A regulator, prosecutor or the company itself opens an investigation into possible "
    "wrongdoing.",
    EventType.SETTLEMENT: "The company agrees to pay or concede to resolve a legal or regulatory matter.",
    EventType.DEBT_DEFAULT: "The company misses a payment, or an event accelerates or increases what it owes.",
    EventType.COVENANT_BREACH: "The company breaches a loan covenant, or needs a waiver or forbearance to avoid one.",
    EventType.CREDIT_DOWNGRADE: "A rating agency downgrades the company or its debt, or credit support is reduced.",
    EventType.GOING_CONCERN: "There is substantial doubt about the company's ability to continue as a going concern.",
    EventType.DELISTING: "The company is notified of delisting or of failing a continued listing standard.",
    EventType.AGREEMENT_TERMINATION: "A material agreement is terminated or not renewed, to the company's detriment.",
    EventType.FAILED_TRANSACTION: "An announced merger, acquisition or sale is terminated or blocked.",
    EventType.CHANGE_IN_CONTROL: "Control of the company changes hands, or a hostile bid is made.",
    EventType.SHAREHOLDER_ACTIVISM: "Shareholders contest the board or management, e.g. a proxy fight or rejected "
    "proposal.",
    EventType.ADVERSE_RIGHTS_CHANGE: "The rights of security holders are materially reduced.",
    EventType.ETHICS_WAIVER: "The company waives its code of ethics for an executive or director.",
    EventType.RESTRUCTURING: "The company commits to layoffs, closures or an exit plan with material costs.",
    EventType.IMPAIRMENT: "The company records a material impairment charge on assets or goodwill.",
    EventType.BANKRUPTCY: "The company or a significant subsidiary enters bankruptcy or receivership.",
    EventType.SERVICE_OUTAGE: "A non-cyber failure stops the company serving its customers, e.g. a system outage.",
    EventType.SUPPLY_CHAIN_DISRUPTION: "A supplier failure or shortage disrupts production or delivery.",
    EventType.PRODUCT_RECALL: "The company recalls products or halts their sale for safety or quality reasons.",
    EventType.CUSTOMER_LOSS: "A significant customer, contract or partner is lost.",
    EventType.LABOR_ACTION: "A strike, lockout or other labour dispute disrupts operations.",
    EventType.FACILITY_INCIDENT: "An accident, disaster, safety shutdown or violation at a facility or mine.",
    EventType.OTHER: "A risk event that fits no other code; describe it in reported_as.",
}


# ------------------------------------------------------------------- 8-K items


class ItemNumber(str, Enum):
    """Every item of SEC Form 8-K."""

    ITEM_1_01 = "1.01"
    ITEM_1_02 = "1.02"
    ITEM_1_03 = "1.03"
    ITEM_1_04 = "1.04"
    ITEM_1_05 = "1.05"
    ITEM_2_01 = "2.01"
    ITEM_2_02 = "2.02"
    ITEM_2_03 = "2.03"
    ITEM_2_04 = "2.04"
    ITEM_2_05 = "2.05"
    ITEM_2_06 = "2.06"
    ITEM_3_01 = "3.01"
    ITEM_3_02 = "3.02"
    ITEM_3_03 = "3.03"
    ITEM_4_01 = "4.01"
    ITEM_4_02 = "4.02"
    ITEM_5_01 = "5.01"
    ITEM_5_02 = "5.02"
    ITEM_5_03 = "5.03"
    ITEM_5_04 = "5.04"
    ITEM_5_05 = "5.05"
    ITEM_5_06 = "5.06"
    ITEM_5_07 = "5.07"
    ITEM_5_08 = "5.08"
    ITEM_6_01 = "6.01"
    ITEM_6_02 = "6.02"
    ITEM_6_03 = "6.03"
    ITEM_6_04 = "6.04"
    ITEM_6_05 = "6.05"
    ITEM_6_06 = "6.06"
    ITEM_7_01 = "7.01"
    ITEM_8_01 = "8.01"
    ITEM_9_01 = "9.01"

    @property
    def section(self) -> int:
        return int(self.value.split(".", 1)[0])


SECTIONS: dict[int, str] = {
    1: "Registrant's Business and Operations",
    2: "Financial Information",
    3: "Securities and Trading Markets",
    4: "Matters Related to Accountants and Financial Statements",
    5: "Corporate Governance and Management",
    6: "Asset-Backed Securities",
    7: "Regulation FD",
    8: "Other Events",
    9: "Financial Statements and Exhibits",
}

# risk: the item itself discloses a negative event. possible: depends on the content.
# unlikely: routine disclosure. never: not an event (exhibit list).
RiskRelevance = Literal["risk", "possible", "unlikely", "never"]


@dataclass(frozen=True)
class Item:
    number: ItemNumber
    title: str
    relevance: RiskRelevance
    typical_event_types: tuple[EventType, ...] = ()
    note: str = ""


_E = EventType
_I = ItemNumber
_CYBER = (_E.RANSOMWARE, _E.DATA_BREACH, _E.UNAUTHORIZED_ACCESS, _E.CYBER_SERVICE_DISRUPTION, _E.CYBER_OTHER)

ITEMS: dict[ItemNumber, Item] = {
    i.number: i
    for i in (
        Item(_I.ITEM_1_01, "Entry into a Material Definitive Agreement", "possible",
             (_E.SETTLEMENT, _E.COVENANT_BREACH), "Risk only for agreements such as settlements or forbearance."),
        Item(_I.ITEM_1_02, "Termination of a Material Definitive Agreement", "possible",
             (_E.AGREEMENT_TERMINATION, _E.CUSTOMER_LOSS, _E.FAILED_TRANSACTION)),
        Item(_I.ITEM_1_03, "Bankruptcy or Receivership", "risk", (_E.BANKRUPTCY,)),
        Item(_I.ITEM_1_04, "Mine Safety - Reporting of Shutdowns and Patterns of Violations", "risk",
             (_E.FACILITY_INCIDENT, _E.REGULATORY_ACTION)),
        Item(_I.ITEM_1_05, "Material Cybersecurity Incidents", "risk", _CYBER),
        Item(_I.ITEM_2_01, "Completion of Acquisition or Disposition of Assets", "unlikely"),
        Item(_I.ITEM_2_02, "Results of Operations and Financial Condition", "possible",
             (_E.ADVERSE_RESULTS, _E.GUIDANCE_CUT, _E.IMPAIRMENT),
             "The primary document often states only headline figures; details are in Exhibit 99."),
        Item(_I.ITEM_2_03, "Creation of a Direct Financial Obligation or an Obligation under an Off-Balance "
             "Sheet Arrangement of a Registrant", "unlikely"),
        Item(_I.ITEM_2_04, "Triggering Events That Accelerate or Increase a Direct Financial Obligation or an "
             "Obligation under an Off-Balance Sheet Arrangement", "risk",
             (_E.DEBT_DEFAULT, _E.COVENANT_BREACH, _E.CREDIT_DOWNGRADE)),
        Item(_I.ITEM_2_05, "Costs Associated with Exit or Disposal Activities", "risk", (_E.RESTRUCTURING,)),
        Item(_I.ITEM_2_06, "Material Impairments", "risk", (_E.IMPAIRMENT,)),
        Item(_I.ITEM_3_01, "Notice of Delisting or Failure to Satisfy a Continued Listing Rule or Standard; "
             "Transfer of Listing", "risk", (_E.DELISTING,), "A voluntary transfer of listing is not a risk."),
        Item(_I.ITEM_3_02, "Unregistered Sales of Equity Securities", "unlikely"),
        Item(_I.ITEM_3_03, "Material Modification to Rights of Security Holders", "possible",
             (_E.ADVERSE_RIGHTS_CHANGE,)),
        Item(_I.ITEM_4_01, "Changes in Registrant's Certifying Accountant", "possible", (_E.AUDITOR_CHANGE,),
             "A risk when the auditor resigns or is dismissed, especially with disagreements."),
        Item(_I.ITEM_4_02, "Non-Reliance on Previously Issued Financial Statements or a Related Audit Report or "
             "Completed Interim Review", "risk", (_E.RESTATEMENT, _E.MATERIAL_WEAKNESS)),
        Item(_I.ITEM_5_01, "Changes in Control of Registrant", "possible", (_E.CHANGE_IN_CONTROL,)),
        Item(_I.ITEM_5_02, "Departure of Directors or Certain Officers; Election of Directors; Appointment of "
             "Certain Officers; Compensatory Arrangements of Certain Officers", "possible",
             (_E.EXECUTIVE_DEPARTURE, _E.DIRECTOR_DEPARTURE),
             "Unplanned departures are risks. Planned successions, appointments and pay changes on their own "
             "are not."),
        Item(_I.ITEM_5_03, "Amendments to Articles of Incorporation or Bylaws; Change in Fiscal Year", "unlikely"),
        Item(_I.ITEM_5_04, "Temporary Suspension of Trading Under Registrant's Employee Benefit Plans", "unlikely"),
        Item(_I.ITEM_5_05, "Amendments to the Registrant's Code of Ethics, or Waiver of a Provision of the Code "
             "of Ethics", "possible", (_E.ETHICS_WAIVER,), "Waivers are risks; amendments usually are not."),
        Item(_I.ITEM_5_06, "Change in Shell Company Status", "unlikely"),
        Item(_I.ITEM_5_07, "Submission of Matters to a Vote of Security Holders", "possible",
             (_E.SHAREHOLDER_ACTIVISM,), "A risk only when a vote goes against the board."),
        Item(_I.ITEM_5_08, "Shareholder Director Nominations", "possible", (_E.SHAREHOLDER_ACTIVISM,)),
        Item(_I.ITEM_6_01, "ABS Informational and Computational Material", "unlikely"),
        Item(_I.ITEM_6_02, "Change of Servicer or Trustee", "unlikely"),
        Item(_I.ITEM_6_03, "Change in Credit Enhancement or Other External Support", "possible",
             (_E.CREDIT_DOWNGRADE,)),
        Item(_I.ITEM_6_04, "Failure to Make a Required Distribution", "risk", (_E.DEBT_DEFAULT,)),
        Item(_I.ITEM_6_05, "Securities Act Updating Disclosure", "unlikely"),
        Item(_I.ITEM_6_06, "Static Pool", "unlikely"),
        Item(_I.ITEM_7_01, "Regulation FD Disclosure", "possible", (),
             "Can carry any risk event; often repeats an announcement made under another item."),
        Item(_I.ITEM_8_01, "Other Events", "possible", (), "Catch-all: can carry any risk event."),
        Item(_I.ITEM_9_01, "Financial Statements and Exhibits", "never", (), "Exhibit list; never an event."),
    )
}  # fmt: skip

_ITEM_TEXT = re.compile(r"^\s*(?:item\s+)?(\d{1,2})\.(\d{1,2})\.?\s*$", re.IGNORECASE)


def normalize_item(raw: str) -> ItemNumber:
    """Map an item as written ('Item 5.02.', '5.2', ' 8.01 ') to its ``ItemNumber``.

    Raises ValueError for text that is not a Form 8-K item.
    """
    m = _ITEM_TEXT.match(raw)
    if not m:
        raise ValueError(f"Not a Form 8-K item: {raw!r}")
    return ItemNumber(f"{int(m.group(1))}.{int(m.group(2)):02d}")


def expected_event_types(number: ItemNumber) -> frozenset[EventType] | None:
    """The only codes an event disclosed under this item should have, or None if any code can fit.

    ``risk`` items allow exactly their typical codes, ``never`` items allow none, and
    every other item is open.
    """
    item = ITEMS[number]
    if item.relevance == "risk":
        return frozenset(item.typical_event_types)
    if item.relevance == "never":
        return frozenset()
    return None
