"""Polanica-Zdrój client-mail gate."""
from tests.mail_city_gate import assert_city_mail_clean


def test_polanica_client_mail_defects_are_gone():
    assert_city_mail_clean("polanica", "Polanica-Zdrój")
