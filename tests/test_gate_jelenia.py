"""Jelenia Góra client-mail gate. The on-disk folder name is missing a letter."""
from tests.mail_city_gate import assert_city_mail_clean


def test_jelenia_client_mail_defects_are_gone():
    assert_city_mail_clean("jelenia", "Jelenia Góra")
