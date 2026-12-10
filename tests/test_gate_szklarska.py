"""Szklarska Poręba client-mail gate."""
from tests.mail_city_gate import assert_city_mail_clean


def test_szklarska_client_mail_defects_are_gone():
    assert_city_mail_clean("szklarska", "Szklarska Poręba")
