"""The pure owner-only judges. They take synthetic facts, so every rule runs on every OS."""

import pytest

from pr_evidence_reviewer.errors import (
    CrossSiteRequestError,
    InvalidApiKeyError,
    KeyStoreCorruptError,
    KeyStoreUnsafeError,
    KeyStoreUnwritableError,
    ReviewerError,
)
from pr_evidence_reviewer.fs.owner_only import (
    UnsafeFileError,
    posix_dir_is_private,
    posix_file_is_owner_only,
)
from pr_evidence_reviewer.fs.windows_acl import (
    ACCESS_ALLOWED_ACE_TYPE,
    ACCESS_DENIED_ACE_TYPE,
    SecurityFacts,
    windows_is_owner_only,
)

ME = "S-1-5-21-1000-2000-3000-1001"
SOMEONE_ELSE = "S-1-5-21-1000-2000-3000-1002"
EVERYONE = "S-1-1-0"
SYSTEM = "S-1-5-18"
ACCESS_ALLOWED_OBJECT_ACE_TYPE = 5
UID = 1000
OTHER_UID = 1001


def facts(
    *aces: tuple[int, str | None], owner: str | None = ME, dacl: bool = True
) -> SecurityFacts:
    return SecurityFacts(owner_sid=owner, dacl_present=dacl, aces=tuple(aces))


@pytest.mark.parametrize(
    ("error", "code", "status"),
    [
        (KeyStoreUnsafeError, "key_store_unsafe", 409),
        (KeyStoreCorruptError, "key_store_corrupt", 409),
        (KeyStoreUnwritableError, "key_store_unwritable", 500),
        (InvalidApiKeyError, "invalid_api_key", 422),
        (CrossSiteRequestError, "cross_site_refused", 403),
    ],
)
def test_key_store_errors_carry_their_code_and_status(
    error: type[ReviewerError], code: str, status: int
) -> None:
    assert issubclass(error, ReviewerError)
    assert error.code == code
    assert error.http_status == status


def test_unsafe_file_error_names_its_reason_only() -> None:
    error = UnsafeFileError("wider")

    assert isinstance(error, OSError)
    assert error.reason == "wider"
    assert "wider" in str(error)


def test_unsafe_file_error_refuses_an_unknown_reason() -> None:
    with pytest.raises(ValueError, match="reason"):
        UnsafeFileError("bogus")  # type: ignore[arg-type]


# --- Windows -------------------------------------------------------------------------------------


def test_windows_a_file_only_the_user_can_open_passes() -> None:
    assert windows_is_owner_only(facts((ACCESS_ALLOWED_ACE_TYPE, ME)), ME)


def test_windows_a_deny_ace_only_narrows_access_so_it_passes() -> None:
    granted = facts((ACCESS_DENIED_ACE_TYPE, EVERYONE), (ACCESS_ALLOWED_ACE_TYPE, ME))

    assert windows_is_owner_only(granted, ME)


@pytest.mark.parametrize(
    "unsafe",
    [
        pytest.param(
            facts((ACCESS_ALLOWED_ACE_TYPE, ME), (ACCESS_ALLOWED_ACE_TYPE, SOMEONE_ELSE)),
            id="another allow SID",
        ),
        pytest.param(facts((ACCESS_ALLOWED_ACE_TYPE, EVERYONE)), id="Everyone"),
        pytest.param(
            facts((ACCESS_ALLOWED_ACE_TYPE, ME), (ACCESS_ALLOWED_ACE_TYPE, SYSTEM)), id="SYSTEM"
        ),
        pytest.param(facts(dacl=False), id="NULL DACL"),
        pytest.param(facts((ACCESS_ALLOWED_ACE_TYPE, ME), owner=SOMEONE_ELSE), id="foreign owner"),
        pytest.param(facts((ACCESS_ALLOWED_ACE_TYPE, ME), owner=None), id="no owner"),
        pytest.param(
            facts((ACCESS_ALLOWED_ACE_TYPE, ME), (ACCESS_ALLOWED_OBJECT_ACE_TYPE, None)),
            id="unknown ACE type",
        ),
        pytest.param(facts((ACCESS_ALLOWED_ACE_TYPE, None)), id="allow ACE without a SID"),
    ],
)
def test_windows_anything_wider_than_the_user_fails(unsafe: SecurityFacts) -> None:
    assert not windows_is_owner_only(unsafe, ME)


def test_security_facts_compare_by_value() -> None:
    assert facts((ACCESS_ALLOWED_ACE_TYPE, ME)) == facts((ACCESS_ALLOWED_ACE_TYPE, ME))


# --- POSIX ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "uid", "expected"),
    [
        (0o100600, UID, True),
        (0o100400, UID, True),
        (0o100700, UID, True),
        (0o100640, UID, False),
        (0o100604, UID, False),
        (0o100644, UID, False),
        (0o100660, UID, False),
        (0o100602, UID, False),
        (0o100600, OTHER_UID, False),
    ],
)
def test_posix_a_file_must_be_the_users_and_closed_to_group_and_others(
    mode: int, uid: int, expected: bool
) -> None:
    assert posix_file_is_owner_only(mode, uid, UID) is expected


@pytest.mark.parametrize(
    ("mode", "uid", "expected"),
    [
        (0o040700, UID, True),
        (0o040755, UID, True),
        (0o040750, UID, True),
        (0o040770, UID, False),
        (0o040702, UID, False),
        (0o040720, UID, False),
        (0o041777, UID, False),
        (0o040700, OTHER_UID, False),
    ],
)
def test_posix_a_folder_must_be_the_users_and_not_writable_by_others(
    mode: int, uid: int, expected: bool
) -> None:
    assert posix_dir_is_private(mode, uid, UID) is expected
