from datetime import date
from pathlib import Path

import pytest

from glowleaf.guards import amounts_in, check_draft
from glowleaf.tests.fakes import CREATORS, MGR, invites, workbook
from glowleaf.workbook import parse_workbook

TODAY = date(2026, 12, 1)


def test_valid_workbook():
    p = parse_workbook(workbook(CREATORS, invites()), TODAY)
    assert p.ok, p.errors
    assert len(p.invitations) == 6 and p.manager_emails == [MGR]


def test_real_user_workbook_if_present():
    f = Path.home() / "Downloads" / "Glowleaf_Input_Data_dup.xlsx"
    if not f.exists():
        pytest.skip("user workbook not on this machine")
    p = parse_workbook(f.read_bytes(), TODAY)
    assert p.ok, p.errors
    assert [i.invite_id for i in p.invitations] == [f"INV-00{k}" for k in range(1, 7)]
    assert all(i.product is None for i in p.invitations)  # the workbook has no product column


@pytest.mark.parametrize("sheets,msg", [(("Creators", None), 'Missing sheet "Invitations"'),
                                       ((None, "Invitations"), 'Missing sheet "Creators"')])
def test_missing_sheet(sheets, msg):
    p = parse_workbook(workbook(CREATORS, invites(), sheets=sheets), TODAY)
    assert not p.ok and any(msg in e for e in p.errors)


def test_unknown_creator():
    inv = invites(2) + [("INV-009", "C999", "Glow Serum Launch", "1 Reel", "2026-12-20", MGR)]
    p = parse_workbook(workbook(CREATORS, inv), TODAY)
    assert any("C999 is not on the Creators sheet" in e for e in p.errors)


def test_creator_without_email():
    cr = [list(c) for c in CREATORS]
    cr[1][2] = None
    p = parse_workbook(workbook(cr, invites(3)), TODAY)
    assert any("email is missing" in e for e in p.errors)
    assert any("C002 has errors" in e for e in p.errors)


def test_missing_manager_email():
    inv = [list(i) for i in invites(2)]
    inv[1][5] = ""
    p = parse_workbook(workbook(CREATORS, inv), TODAY)
    assert any("manager email is missing" in e for e in p.errors)
    assert p.seen_manager_emails == {MGR}  # still known, so the manager can be told


def test_manager_from_designation_sheet():
    inv = [list(i) for i in invites(2)]
    for r in inv:
        r[5] = ""
    p = parse_workbook(workbook(CREATORS, inv, extra_sheets={"Team": [("name", "designation", "email"),
                                                                      ("Asha", "Manager", "asha@glowleaf.test"),
                                                                      ("Ravi", "Intern", "ravi@glowleaf.test")]}), TODAY)
    assert p.ok, p.errors
    assert p.manager_emails == ["asha@glowleaf.test"]


@pytest.mark.parametrize("row_change,msg", [((4, "abc"), "standard_fee"), ((5, 5000), "lower than standard_fee"),
                                            ((2, "not-an-email"), "not a valid address")])
def test_bad_creator_values(row_change, msg):
    cr = [list(c) for c in CREATORS]
    cr[0][row_change[0]] = row_change[1]
    p = parse_workbook(workbook(cr, invites(1)), TODAY)
    assert any(msg in e for e in p.errors), p.errors


def test_duplicate_invite_and_bad_date():
    inv = invites(2) + [("INV-001", "C003", "X", "1 Reel", "someday", MGR)]
    p = parse_workbook(workbook(CREATORS, inv), TODAY)
    assert any("appears more than once" in e for e in p.errors)
    assert any("not a date" in e for e in p.errors)


def test_not_excel():
    assert not parse_workbook(b"hello", TODAY).ok


def test_amounts_and_draft_checks():
    assert amounts_in("can we do 12k? or ₹1,20,000") == {12000, 120000}
    assert amounts_in("post by 15 December 2026, 2 reels") == set()
    assert check_draft("Hi Riya,\n\nWe can do ₹12,000 for this. Please confirm.\n\nThanks", {12000}, must_mention=12000) == []
    assert check_draft("Hi Riya,\n\nWe can do ₹15,000 for this. Please confirm.\n\nThanks", {12000})
    assert check_draft("Hi [Creator Name], we can do it, thanks a lot for this.", set())


def test_amounts_in_words_and_signatures():
    assert amounts_in("I need one lakh") == {100000}
    assert amounts_in("ek lakh chahiye") == {100000}
    assert amounts_in("Thanks,\n+1 (669) 222-1909") == set()
    assert amounts_in("call +91 98765 43210, my fee is 15000") == {15000}
