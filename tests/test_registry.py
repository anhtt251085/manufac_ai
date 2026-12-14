from pathlib import Path

from manufac_ai import registry

ROOT = Path(__file__).resolve().parents[1]


def base(**kw):
    d = dict(id="x", kind="dataset", url="u", license="MIT", license_verified=True,
             status="approved", permitted_purposes=("research",), owner="o",
             deletion_policy="n/a")
    d.update(kw)
    return registry.Asset(**d)


def test_committed_register_passes():
    assert registry.check(registry.load(ROOT / "registry" / "assets.toml")) == []


def test_nc_cannot_be_used_commercially():
    errs = registry.check([base(license="CC-BY-NC-4.0",
                                permitted_purposes=("commercial_training",))])
    assert any("non-commercial" in e for e in errs)


def test_unverified_cannot_be_approved():
    assert registry.check([base(license="VERIFY", license_verified=False)])


def test_agpl_must_be_excluded():
    assert registry.check([base(license="AGPL-3.0", permitted_purposes=())])


def test_runtime_allowed():
    assets = registry.load(ROOT / "registry" / "assets.toml")
    assert not registry.allowed(assets, "mvtec-ad", "commercial_training")
    assert registry.allowed(assets, "mvtec-ad", "research")
    assert not registry.allowed(assets, "orcaslicer", "research")
    assert not registry.allowed(assets, "mfcad", "commercial_training")
    assert registry.allowed(assets, "tla-synthetic-drawings", "commercial_training")
    assert not registry.allowed(assets, "nonexistent", "research")
