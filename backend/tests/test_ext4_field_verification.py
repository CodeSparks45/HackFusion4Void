"""Extension 4: field verification of repairs and anti-spoofing evidence checks."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import random
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest

from app.ai.repair_scene_compare import SceneComparison
from app.api.deps import get_db
from app.config import settings
from app.core.rate_limit import reset_rate_limiters
from app.core.security import configure_argon2_concurrency, create_access_token, hash_password
from app.db.session import create_db_engine, create_session_factory
from app.db.types import utc_now
from app.ingestion.loader import ingest_datasets
from app.main import app
from app.models import Grievance, GrievanceAssignment, User, UserRole
from app.services import field_verification_service as fvs
from app.services import officer_workspace_service as ows
from app.services.field_verification_service import extract_photo_metadata, haversine_m
from app.services.image_fingerprint import compare_fingerprints, fingerprint_image

BACKEND_DIR = Path(__file__).resolve().parents[1]
SYNTHETIC_DATA_DIR = BACKEND_DIR.parent / "data" / "synthetic"
SECRET = "test-only-ext4-field-verification-secret-key-1234!"
SITE_LAT, SITE_LON = 19.1383, 77.3210


# --------------------------------------------------------------------------- image helpers


def scene(seed: int, size: tuple[int, int] = (640, 480)) -> Image.Image:
    rng = random.Random(seed)
    img = Image.new("RGB", size, (rng.randrange(60, 200),) * 3)
    draw = ImageDraw.Draw(img)
    for _ in range(45):
        x0, y0 = rng.randrange(size[0]), rng.randrange(size[1])
        draw.rectangle(
            [x0, y0, x0 + rng.randrange(20, 220), y0 + rng.randrange(20, 170)],
            fill=tuple(rng.randrange(256) for _ in range(3)),
        )
    return img


def _dms(value: float) -> tuple[tuple[int, int], ...]:
    value = abs(value)
    deg = int(value)
    minutes = int((value - deg) * 60)
    seconds = round(((value - deg) * 60 - minutes) * 60 * 1000)
    return ((deg, 1), (minutes, 1), (seconds, 1000))


def jpeg(
    img: Image.Image,
    *,
    lat: float | None = None,
    lon: float | None = None,
    taken: datetime | None = None,
    camera: bool = True,
    quality: int = 90,
) -> bytes:
    exif = Image.Exif()
    if camera:
        exif[271] = "TestCam"
        exif[272] = "Model 1"
    if taken is not None:
        # Stored as local time in the deployment zone (UTC+05:30) with an explicit offset tag.
        local = taken.astimezone(timezone(timedelta(hours=5, minutes=30)))
        exif_ifd = exif.get_ifd(0x8769)
        exif_ifd[36867] = local.strftime("%Y:%m:%d %H:%M:%S")
        exif_ifd[36880] = "+05:30"
    if lat is not None and lon is not None:
        gps = exif.get_ifd(0x8825)
        gps[1] = "N" if lat >= 0 else "S"
        gps[2] = tuple(a / b for a, b in _dms(lat))
        gps[3] = "E" if lon >= 0 else "W"
        gps[4] = tuple(a / b for a, b in _dms(lon))
    out = BytesIO()
    img.save(out, format="JPEG", quality=quality, exif=exif)
    return out.getvalue()


class StubScene:
    def __init__(self, comparison: SceneComparison) -> None:
        self.comparison = comparison

    def compare(self, **_kwargs) -> SceneComparison:
        return self.comparison


GOOD_SCENE = SceneComparison(
    available=True,
    same_place="SAME",
    repair_visible="YES",
    change_summary="The pothole in the road is filled and the surface is level.",
    confidence=0.9,
    model_name="gemini-3.5-flash-lite",
)


# --------------------------------------------------------------------------- fixture


def _alembic(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _grievance(citizen_id: str, key: str, *, lat: float | None, lon: float | None, created_hours_ago: int) -> Grievance:
    now = utc_now()
    return Grievance(
        grievance_id=str(uuid.uuid4()),
        citizen_user_id=citizen_id,
        idempotency_key=key,
        idempotency_request_hash="c" * 64,
        category_id="C001",
        department_id="D001",
        title="Large pothole near the market",
        complaint_text="A deep pothole on the main road near the market gate is damaging vehicles.",
        input_language="en",
        broad_location_taluka="Nanded",
        broad_location_locality="Ward 5",
        location_source="GPS_AUTO" if lat is not None else "MANUAL",
        latitude=lat,
        longitude=lon,
        citizen_confirmed=True,
        priority="HIGH",
        status="IN_PROGRESS",
        policy_category="Roads",
        policy_subcategory="Potholes",
        policy_department_id="D001",
        policy_department_name="Public Works",
        policy_default_priority="HIGH",
        policy_sla_days=5,
        policy_sensitive=False,
        policy_identity_hiding=False,
        policy_auto_resolution_allowed=False,
        policy_auto_close_allowed=False,
        policy_requires_human_review=True,
        policy_routing_mode="HUMAN_REVIEW_REQUIRED",
        policy_note="Standard routing",
        sla_due_at=now + timedelta(days=3),
        created_at=now - timedelta(hours=created_hours_ago),
    )


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_url = f"sqlite:///{(tmp_path / 'ext4.db').as_posix()}"
    command.upgrade(_alembic(db_url), "head")
    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    with session_factory() as db:
        ingest_datasets(db, SYNTHETIC_DATA_DIR)
        db.commit()

    store = tmp_path / "evidence"
    store.mkdir()
    monkeypatch.setattr(ows, "EVIDENCE_STORAGE_DIR", store)
    monkeypatch.setattr(fvs, "EVIDENCE_STORAGE_DIR", store)
    monkeypatch.setattr(settings, "jwt_secret_key", SECRET)
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "ai_provider", "mock")
    monkeypatch.setattr(settings, "field_verification_required", False)
    reset_rate_limiters()
    configure_argon2_concurrency(settings.argon2_max_concurrency)

    def _override() -> Generator:
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override

    pw = hash_password("StrongOfficerPass!123")

    def mk(email: str, role: UserRole, **kw) -> User:
        return User(
            user_id=str(uuid.uuid4()),
            email=email,
            full_name=email.split("@")[0],
            password_hash=pw,
            role=role.value,
            is_active=True,
            token_version=1,
            **kw,
        )

    with session_factory() as db:
        citizen = mk("cit.e4@nanded.demo.invalid", UserRole.CITIZEN)
        officer = mk("off.e4@nanded.demo.invalid", UserRole.OFFICER, department_id="D001", officer_level="duty")
        senior = mk("senior.e4@nanded.demo.invalid", UserRole.OFFICER, department_id="D001", officer_level="senior")
        admin = mk("adm.e4@nanded.demo.invalid", UserRole.ADMIN)
        db.add_all([citizen, officer, senior, admin])
        db.flush()
        g_a = _grievance(citizen.user_id, "idem-e4-a", lat=SITE_LAT, lon=SITE_LON, created_hours_ago=48)
        g_b = _grievance(citizen.user_id, "idem-e4-b", lat=SITE_LAT, lon=SITE_LON, created_hours_ago=48)
        g_manual = _grievance(citizen.user_id, "idem-e4-m", lat=None, lon=None, created_hours_ago=48)
        db.add_all([g_a, g_b, g_manual])
        db.flush()
        for g in (g_a, g_b, g_manual):
            db.add(
                GrievanceAssignment(
                    grievance_id=g.grievance_id,
                    officer_user_id=officer.user_id,
                    assigned_by_user_id=admin.user_id,
                    assigned_by_actor_type="ADMIN",
                    department_id="D001",
                    assignment_reason="Ext4 test",
                    is_active=True,
                )
            )
        db.commit()
        tokens = {
            name: create_access_token(user_id=u.user_id, role=u.role, token_version=1, secret_key=SECRET)[0]
            for name, u in (("citizen", citizen), ("officer", officer), ("senior", senior))
        }
        ids = {"a": g_a.grievance_id, "b": g_b.grievance_id, "manual": g_manual.grievance_id}

    with TestClient(app) as client:
        yield client, tokens, ids

    app.dependency_overrides.clear()
    engine.dispose()


def hdr(tokens, who="officer"):
    return {"Authorization": f"Bearer {tokens[who]}"}


def upload(client, tokens, gid, data: bytes, stage: str, name: str = "p.jpg") -> str:
    res = client.post(
        f"/api/v1/officer/grievances/{gid}/evidence",
        headers=hdr(tokens),
        files={"file": (name, data, "image/jpeg")},
        data={"evidence_stage": stage},
    )
    assert res.status_code == 201, res.text
    return res.json()["evidence_id"]


@pytest.fixture(autouse=True)
def _stub_ai(monkeypatch: pytest.MonkeyPatch):
    """Default to a confident scene comparison so tests isolate one signal at a time."""
    state = {"comparison": GOOD_SCENE}

    class _P:
        def compare(self, **kw):
            return state["comparison"]

    monkeypatch.setattr(fvs, "GeminiSceneComparisonProvider", lambda: _P())
    return state


def verify(client, tokens, gid, **body):
    return client.post(f"/api/v1/officer/grievances/{gid}/repair-verification", headers=hdr(tokens), json=body)


def checks_by_name(payload: dict) -> dict:
    return {c["check"]: c for c in payload["checks"]}


# --------------------------------------------------------------------------- unit tests


def test_haversine_and_exif_roundtrip() -> None:
    assert haversine_m(SITE_LAT, SITE_LON, SITE_LAT, SITE_LON) == 0
    assert 100 < haversine_m(SITE_LAT, SITE_LON, SITE_LAT + 0.002, SITE_LON) < 300
    taken = datetime(2026, 12, 29, 10, 30, tzinfo=timezone.utc)
    meta = extract_photo_metadata(jpeg(scene(1), lat=SITE_LAT, lon=SITE_LON, taken=taken))
    assert meta.has_exif
    assert abs(meta.latitude - SITE_LAT) < 0.0005 and abs(meta.longitude - SITE_LON) < 0.0005
    assert meta.taken_at == taken
    bare = extract_photo_metadata(jpeg(scene(1), camera=False))
    assert bare.latitude is None and bare.taken_at is None
    assert extract_photo_metadata(b"not an image") == extract_photo_metadata(b"also not")


def test_fingerprint_catches_resave_resize_and_center_crop_but_not_other_scenes() -> None:
    base = scene(7)
    fp = fingerprint_image(jpeg(base, quality=92))
    resaved = fingerprint_image(jpeg(base, quality=55))
    assert compare_fingerprints(resaved, fp).kind == "NEAR_DUPLICATE"
    smaller = fingerprint_image(jpeg(base.resize((320, 240))))
    assert compare_fingerprints(smaller, fp).kind == "NEAR_DUPLICATE"
    w, h = base.size
    cropped = fingerprint_image(jpeg(base.crop((int(w * 0.1), int(h * 0.1), int(w * 0.9), int(h * 0.9)))))
    assert compare_fingerprints(cropped, fp) is not None
    assert compare_fingerprints(cropped, fp).kind in {"CROP_OF_OTHER", "NEAR_DUPLICATE"}
    for seed in range(100, 130):
        assert compare_fingerprints(fingerprint_image(jpeg(scene(seed))), fp) is None, seed


def test_plain_images_are_never_called_matches() -> None:
    flat = fingerprint_image(jpeg(Image.new("RGB", (400, 300), (120, 120, 120))))
    assert flat.is_flat
    assert compare_fingerprints(flat, flat) is None


# --------------------------------------------------------------------------- API behaviour


def test_plausible_repair_is_consistent_and_resolving_is_allowed(env) -> None:
    client, tokens, ids = env
    gid = ids["a"]
    now = datetime.now(timezone.utc)
    upload(client, tokens, gid, jpeg(scene(11), lat=SITE_LAT, lon=SITE_LON, taken=now - timedelta(days=1)), "BEFORE")
    upload(client, tokens, gid, jpeg(scene(12), lat=SITE_LAT + 0.0003, lon=SITE_LON, taken=now - timedelta(minutes=5)), "AFTER")

    res = verify(client, tokens, gid)
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "CONSISTENT", body
    checks = checks_by_name(body)
    assert checks["LOCATION"]["outcome"] == "MATCH"
    assert checks["TIME"]["outcome"] == "MATCH"
    assert checks["REUSE"]["outcome"] == "MATCH"
    assert checks["SCENE"]["outcome"] == "MATCH"
    assert "filled" in body["change_summary"]
    assert body["holds_resolution"] is False
    assert "cannot prove" in body["disclaimer"]


def test_reused_resized_and_cropped_photos_are_held_for_senior_review(env) -> None:
    client, tokens, ids = env
    now = datetime.now(timezone.utc)
    fresh = dict(lat=SITE_LAT, lon=SITE_LON, taken=now - timedelta(minutes=5))
    original = scene(21)

    # Genuine repair on complaint A uses the original photo.
    upload(client, tokens, ids["a"], jpeg(scene(20), **fresh), "BEFORE")
    upload(client, tokens, ids["a"], jpeg(original, **fresh), "AFTER")
    assert verify(client, tokens, ids["a"]).json()["status"] == "CONSISTENT"

    # Complaint B: same file, then a re-saved smaller copy, then a cropped copy.
    upload(client, tokens, ids["b"], jpeg(scene(22), **fresh), "BEFORE")
    for label, variant in (
        ("identical", jpeg(original, **fresh)),
        ("resized", jpeg(original.resize((400, 300)), **fresh)),
        ("cropped", jpeg(original.crop((50, 40, 590, 440)), **fresh)),
    ):
        after_id = upload(client, tokens, ids["b"], variant, "AFTER", name=f"{label}.jpg")
        body = verify(client, tokens, ids["b"], after_evidence_id=after_id).json()
        assert body["status"] == "NEEDS_REVIEW", (label, body)
        assert checks_by_name(body)["REUSE"]["outcome"] == "SUSPICIOUS", label
        assert "another complaint" in checks_by_name(body)["REUSE"]["detail"]
        assert body["holds_resolution"] is True


def test_held_case_cannot_be_resolved_until_a_different_senior_accepts(env) -> None:
    client, tokens, ids = env
    now = datetime.now(timezone.utc)
    fresh = dict(lat=SITE_LAT, lon=SITE_LON, taken=now - timedelta(minutes=5))
    shared = jpeg(scene(31), **fresh)
    upload(client, tokens, ids["a"], jpeg(scene(30), **fresh), "BEFORE")
    upload(client, tokens, ids["a"], shared, "AFTER")
    verify(client, tokens, ids["a"])
    upload(client, tokens, ids["b"], jpeg(scene(32), **fresh), "BEFORE")
    upload(client, tokens, ids["b"], shared, "AFTER")
    held = verify(client, tokens, ids["b"]).json()
    assert held["status"] == "NEEDS_REVIEW"

    resolve = {"target_status": "RESOLVED", "resolution_summary": "Filled the pothole.", "citizen_summary": "The pothole was repaired."}
    blocked = client.post(f"/api/v1/officer/grievances/{ids['b']}/transition", headers=hdr(tokens), json=resolve)
    assert blocked.status_code == 409, blocked.text
    assert "senior review" in blocked.json()["detail"]

    # A duty officer cannot review; the review queue is senior-only.
    assert client.get("/api/v1/officer/repair-reviews", headers=hdr(tokens)).status_code == 403
    denied = client.post(
        f"/api/v1/officer/repair-verifications/{held['verification_id']}/review",
        headers=hdr(tokens),
        json={"decision": "ACCEPTED", "note": "I checked it myself"},
    )
    assert denied.status_code == 403

    queue = client.get("/api/v1/officer/repair-reviews", headers=hdr(tokens, "senior"))
    assert queue.status_code == 200
    assert [i["grievance_id"] for i in queue.json()["items"]] == [ids["b"]]

    short = client.post(
        f"/api/v1/officer/repair-verifications/{held['verification_id']}/review",
        headers=hdr(tokens, "senior"),
        json={"decision": "ACCEPTED", "note": "ok"},
    )
    assert short.status_code == 422

    ok = client.post(
        f"/api/v1/officer/repair-verifications/{held['verification_id']}/review",
        headers=hdr(tokens, "senior"),
        json={"decision": "ACCEPTED", "note": "Visited the site; the repair is real."},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["review_decision"] == "ACCEPTED"
    assert ok.json()["holds_resolution"] is False
    again = client.post(
        f"/api/v1/officer/repair-verifications/{held['verification_id']}/review",
        headers=hdr(tokens, "senior"),
        json={"decision": "ACCEPTED", "note": "Second review attempt"},
    )
    assert again.status_code == 409

    done = client.post(f"/api/v1/officer/grievances/{ids['b']}/transition", headers=hdr(tokens), json=resolve)
    assert done.status_code == 200, done.text


def test_asking_for_more_evidence_keeps_the_hold(env) -> None:
    client, tokens, ids = env
    now = datetime.now(timezone.utc)
    fresh = dict(lat=SITE_LAT, lon=SITE_LON, taken=now - timedelta(minutes=5))
    shared = jpeg(scene(41), **fresh)
    upload(client, tokens, ids["a"], jpeg(scene(40), **fresh), "BEFORE")
    upload(client, tokens, ids["a"], shared, "AFTER")
    verify(client, tokens, ids["a"])
    upload(client, tokens, ids["b"], jpeg(scene(42), **fresh), "BEFORE")
    upload(client, tokens, ids["b"], shared, "AFTER")
    held = verify(client, tokens, ids["b"]).json()
    res = client.post(
        f"/api/v1/officer/repair-verifications/{held['verification_id']}/review",
        headers=hdr(tokens, "senior"),
        json={"decision": "MORE_EVIDENCE_REQUESTED", "note": "Please photograph the site again."},
    )
    assert res.status_code == 200
    assert res.json()["holds_resolution"] is True
    assert "more evidence" in res.json()["hold_reason"]


def test_wrong_place_is_suspicious_not_rejected(env) -> None:
    client, tokens, ids = env
    now = datetime.now(timezone.utc)
    upload(client, tokens, ids["a"], jpeg(scene(50), lat=SITE_LAT, lon=SITE_LON, taken=now - timedelta(hours=20)), "BEFORE")
    upload(client, tokens, ids["a"], jpeg(scene(51), lat=SITE_LAT + 0.05, lon=SITE_LON + 0.05, taken=now - timedelta(minutes=3)), "AFTER")
    body = verify(client, tokens, ids["a"]).json()
    checks = checks_by_name(body)
    assert checks["LOCATION"]["outcome"] == "SUSPICIOUS"
    assert "km" in checks["LOCATION"]["detail"]
    assert checks["BEFORE_AFTER_PLACE"]["outcome"] == "SUSPICIOUS"
    assert body["status"] == "NEEDS_REVIEW"
    assert "rejected" not in body["summary"].lower().replace("nothing is rejected", "")


def test_missing_location_and_time_ask_for_more_evidence_and_do_not_accuse(env) -> None:
    client, tokens, ids = env
    upload(client, tokens, ids["a"], jpeg(scene(60)), "BEFORE")
    upload(client, tokens, ids["a"], jpeg(scene(61), camera=False), "AFTER")
    body = verify(client, tokens, ids["a"]).json()
    checks = checks_by_name(body)
    assert checks["LOCATION"]["outcome"] == "UNCERTAIN"
    assert checks["TIME"]["outcome"] == "UNCERTAIN"
    assert "does not mean" in checks["LOCATION"]["detail"]
    assert body["status"] == "NEEDS_MORE_EVIDENCE"
    assert not any(c["outcome"] == "SUSPICIOUS" for c in body["checks"])
    assert body["holds_resolution"] is True


def test_photo_taken_before_the_complaint_or_in_the_future_is_suspicious(env) -> None:
    client, tokens, ids = env
    now = datetime.now(timezone.utc)
    upload(client, tokens, ids["a"], jpeg(scene(70), lat=SITE_LAT, lon=SITE_LON, taken=now - timedelta(hours=20)), "BEFORE")
    upload(client, tokens, ids["a"], jpeg(scene(71), lat=SITE_LAT, lon=SITE_LON, taken=now - timedelta(days=30)), "AFTER")
    body = verify(client, tokens, ids["a"]).json()
    assert checks_by_name(body)["TIME"]["outcome"] == "SUSPICIOUS"
    assert "before the complaint" in checks_by_name(body)["TIME"]["detail"]

    upload(client, tokens, ids["b"], jpeg(scene(72), lat=SITE_LAT, lon=SITE_LON, taken=now - timedelta(hours=20)), "BEFORE")
    upload(client, tokens, ids["b"], jpeg(scene(73), lat=SITE_LAT, lon=SITE_LON, taken=now + timedelta(days=2)), "AFTER")
    future = verify(client, tokens, ids["b"]).json()
    assert checks_by_name(future)["TIME"]["outcome"] == "SUSPICIOUS"
    assert "future" in checks_by_name(future)["TIME"]["detail"]


def test_complaint_without_map_position_is_uncertain_not_suspicious(env) -> None:
    client, tokens, ids = env
    now = datetime.now(timezone.utc)
    upload(client, tokens, ids["manual"], jpeg(scene(80), lat=SITE_LAT, lon=SITE_LON, taken=now - timedelta(hours=1)), "BEFORE")
    upload(client, tokens, ids["manual"], jpeg(scene(81), lat=SITE_LAT, lon=SITE_LON, taken=now - timedelta(minutes=1)), "AFTER")
    body = verify(client, tokens, ids["manual"]).json()
    assert checks_by_name(body)["LOCATION"]["outcome"] == "UNCERTAIN"
    assert "typed address" in checks_by_name(body)["LOCATION"]["detail"]


def test_ai_scene_comparison_different_place_and_unavailable(env, _stub_ai) -> None:
    client, tokens, ids = env
    now = datetime.now(timezone.utc)
    ok = dict(lat=SITE_LAT, lon=SITE_LON, taken=now - timedelta(minutes=2))
    upload(client, tokens, ids["a"], jpeg(scene(90), **ok), "BEFORE")
    upload(client, tokens, ids["a"], jpeg(scene(91), **ok), "AFTER")

    _stub_ai["comparison"] = SceneComparison(
        available=True, same_place="DIFFERENT", repair_visible="UNSURE", change_summary="The road surface differs.", confidence=0.8, model_name="gemini-3.5-flash-lite"
    )
    diff = verify(client, tokens, ids["a"]).json()
    assert checks_by_name(diff)["SCENE"]["outcome"] == "SUSPICIOUS"
    assert diff["status"] == "NEEDS_REVIEW"

    _stub_ai["comparison"] = SceneComparison(available=False, note="Automatic comparison was not available.")
    unavailable = verify(client, tokens, ids["a"]).json()
    scene_check = checks_by_name(unavailable)["SCENE"]
    assert scene_check["outcome"] == "UNCERTAIN" and scene_check["blocking"] is False
    assert unavailable["status"] == "CONSISTENT"  # a human still compares the photos before closing

    _stub_ai["comparison"] = SceneComparison(available=True, same_place="SAME", repair_visible="NO", change_summary="No change is visible.", confidence=0.7, model_name="g")
    nothing = verify(client, tokens, ids["a"]).json()
    assert nothing["status"] == "NEEDS_MORE_EVIDENCE"


def test_after_photo_must_be_the_officers_own_and_exist(env) -> None:
    client, tokens, ids = env
    none = verify(client, tokens, ids["a"])
    assert none.status_code == 422
    assert "after photo" in none.json()["detail"].lower()
    other = verify(client, tokens, ids["a"], after_evidence_id=str(uuid.uuid4()))
    assert other.status_code == 404
    assert client.get(f"/api/v1/officer/grievances/{ids['a']}/repair-verification", headers=hdr(tokens)).json() is None
    assert verify(client, {"officer": tokens["citizen"]}, ids["a"]).status_code == 403


def test_policy_flag_requires_a_check_before_resolving(env, monkeypatch) -> None:
    client, tokens, ids = env
    monkeypatch.setattr(settings, "field_verification_required", True)
    resolve = {"target_status": "RESOLVED", "resolution_summary": "Filled the pothole.", "citizen_summary": "The pothole was repaired."}
    res = client.post(f"/api/v1/officer/grievances/{ids['a']}/transition", headers=hdr(tokens), json=resolve)
    assert res.status_code == 409
    assert "Check the repair" in res.json()["detail"]
    monkeypatch.setattr(settings, "field_verification_required", False)
    ok = client.post(f"/api/v1/officer/grievances/{ids['a']}/transition", headers=hdr(tokens), json=resolve)
    assert ok.status_code == 200, ok.text
