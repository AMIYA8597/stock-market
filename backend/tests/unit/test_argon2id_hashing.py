"""Unit tests for Argon2id password hashing, verification, legacy bcrypt migration,
and OWASP parameter floor enforcement.
"""

from __future__ import annotations

import bcrypt
import pytest
from argon2 import PasswordHasher
from argon2 import Type as Argon2Type
from pydantic import ValidationError

from app.core.config import Settings
from app.core.otp import hash_password, password_needs_rehash, verify_password


def test_hash_password_produces_argon2id_with_production_params():
    hashed = hash_password("CorrectHorseBatteryStaple!2026")
    assert hashed.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert len(hashed) <= 255  # fits users.password_hash VARCHAR(255)
    assert verify_password("CorrectHorseBatteryStaple!2026", hashed) is True
    assert verify_password("WrongPassword!2026", hashed) is False
    assert password_needs_rehash(hashed) is False


def test_hash_password_uses_unique_random_salts():
    pw = "SamePassword!2026"
    h1 = hash_password(pw)
    h2 = hash_password(pw)
    assert h1 != h2
    assert verify_password(pw, h1) is True
    assert verify_password(pw, h2) is True


def test_hash_password_does_not_truncate_beyond_72_bytes():
    prefix = "A" * 72
    pw_a = prefix + "_suffix_ALPHA!"
    pw_b = prefix + "_suffix_BRAVO!"
    hashed_a = hash_password(pw_a)
    assert verify_password(pw_a, hashed_a) is True
    assert verify_password(pw_b, hashed_a) is False


def test_legacy_bcrypt_verifies_and_flags_rehash():
    pw = "LegacyBcryptUser!2026"
    legacy_hash = bcrypt.hashpw(pw.encode("utf-8"), bcrypt.gensalt()).decode("ascii")
    assert legacy_hash.startswith("$2b$")
    assert verify_password(pw, legacy_hash) is True
    assert verify_password("WrongPassword!", legacy_hash) is False
    assert password_needs_rehash(legacy_hash) is True


def test_outdated_argon2id_params_flag_rehash():
    weak_hasher = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1, type=Argon2Type.ID)
    old_hash = weak_hasher.hash("OldParamsPassword!2026")
    assert old_hash.startswith("$argon2id$")
    assert verify_password("OldParamsPassword!2026", old_hash) is True
    assert password_needs_rehash(old_hash) is True


def test_argon2i_argon2d_plaintext_and_invalid_hashes_are_rejected():
    pw = "StrongPassword!2026"
    argon2i_hash = PasswordHasher(type=Argon2Type.I).hash(pw)
    argon2d_hash = PasswordHasher(type=Argon2Type.D).hash(pw)
    assert verify_password(pw, argon2i_hash) is False
    assert verify_password(pw, argon2d_hash) is False
    assert verify_password(pw, pw) is False
    assert verify_password(pw, "") is False
    assert verify_password("", hash_password(pw)) is False
    assert verify_password(pw, "not-a-valid-hash") is False
    assert password_needs_rehash(argon2i_hash) is True
    assert password_needs_rehash("") is True


def test_config_rejects_weak_algorithm_and_below_owasp_floors():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, PASSWORD_HASH_ALGORITHM="bcrypt")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, PASSWORD_HASH_ALGORITHM="md5")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ARGON2_MEMORY_COST_KIB=4096)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ARGON2_TIME_COST=1)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ARGON2_HASH_LEN=16)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ARGON2_SALT_LEN=8)

    cfg = Settings(_env_file=None, PASSWORD_HASH_ALGORITHM="argon2")
    assert cfg.PASSWORD_HASH_ALGORITHM == "argon2id"
    assert cfg.ARGON2_MEMORY_COST_KIB == 65536
    assert cfg.ARGON2_TIME_COST == 3
    assert cfg.ARGON2_PARALLELISM == 4
