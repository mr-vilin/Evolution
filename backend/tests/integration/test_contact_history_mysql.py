from test_contact_event_history import (
    test_new_publication_during_detail_read_forces_second_read as assert_competing_publication,
    test_worker_applies_two_renames_without_reading_latest_detail as assert_two_renames,
    test_queued_evidence_preserves_first_delivery_and_missing_sides as assert_first_delivery,
)


def test_contact_evidence(mysql_sessions):
    assert_first_delivery(mysql_sessions)


def test_contact_publications(mysql_sessions):
    assert_two_renames(mysql_sessions)


def test_competing_contact_publication(mysql_sessions):
    assert_competing_publication(mysql_sessions)
