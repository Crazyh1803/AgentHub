from pathlib import Path

from app import toolfinder as tf
from app.settings import ROOT

CATALOG = """
video_generation:
  free:
    - id: big
      what: a big model
      method: comfy_models
      files: [{url: "https://x/big", to: diffusion_models/big.safetensors, size_gb: 20}]
      needs: {vram_gb: 24}
      licence: Apache-2.0
      becomes: comfyui workflow=big
    - id: small
      what: a small model
      method: comfy_models
      files: [{url: "https://x/a", to: diffusion_models/a.safetensors, size_gb: 3},
              {url: "https://x/b", to: vae/b.safetensors, size_gb: 1}]
      needs: {vram_gb: 8, disk_gb: 2}
      licence: MIT
      becomes: comfyui workflow=small
      checked: true
  paid:
    - {id: cloud, what: a cloud model, cost: per second}
music:
  paid:
    - {id: songs, what: a song API, cost: per song}
broken: [1, 2]
"""

LAPTOP = tf.Machine(vram_gb=8.0, ram_gb=16, free_gb=500)


def setup(tmp_path, text=CATALOG):
    path = tmp_path / "catalog.yaml"
    path.write_text(text, encoding="utf-8")
    models = tmp_path / "models"
    return tf.load_catalog(path), tf.Settings(comfyui_models=models, tools_root=tmp_path / "tools")


def test_the_catalog_loads_free_first_and_skips_bad_parts(tmp_path):
    catalog, _ = setup(tmp_path)
    assert [o.id for o in catalog["video_generation"]] == ["big", "small", "cloud"]
    assert catalog["video_generation"][1].size_gb == 4            # files beat a smaller disk_gb
    assert "broken" not in catalog
    assert tf.load_catalog(tmp_path / "missing.yaml") == {}


def test_the_first_free_option_that_fits_is_offered(tmp_path):
    catalog, settings = setup(tmp_path)
    found = tf.resolve("video_generation", catalog, settings, lambda folder: LAPTOP)
    assert (found.kind, found.option.id) == (tf.FREE_FIT, "small")
    assert "free option: small, a small model (4 GB, MIT), not installed" in found.note("video_generation")
    assert "checked" not in found.note("video_generation")


def test_an_installed_option_is_used_even_if_another_would_fit(tmp_path):
    catalog, settings = setup(tmp_path)
    for name in ("diffusion_models/a.safetensors", "vae/b.safetensors"):
        (settings.comfyui_models / name).parent.mkdir(parents=True, exist_ok=True)
        (settings.comfyui_models / name).write_bytes(b"x")
    found = tf.resolve("video_generation", catalog, settings, lambda folder: tf.Machine(None, None, 0))
    assert (found.kind, found.option.id) == (tf.INSTALLED, "small")
    assert found.note("video_generation").endswith("use it as comfyui workflow=small")


def test_one_missing_file_means_not_installed(tmp_path):
    catalog, settings = setup(tmp_path)
    (settings.comfyui_models / "vae").mkdir(parents=True)
    (settings.comfyui_models / "vae" / "b.safetensors").write_bytes(b"x")
    assert not tf.installed(catalog["video_generation"][1], settings)


def test_options_that_dont_fit_say_why_and_paid_ones_are_listed(tmp_path):
    catalog, settings = setup(tmp_path)
    found = tf.resolve("video_generation", catalog, settings, lambda folder: tf.Machine(None, 16, 33))
    assert found.kind == tf.NO_FIT
    note = found.note("video_generation")
    assert "big: needs an NVIDIA GPU with 24 GB, none found" in note
    assert "small: needs an NVIDIA GPU with 8 GB, none found, 4 GB would leave 29 GB free, under the 30 GB" in note
    assert note.endswith("Paid: cloud (a cloud model, per second)")


def test_the_disk_check_counts_only_files_still_missing(tmp_path):
    catalog, settings = setup(tmp_path)
    (settings.comfyui_models / "diffusion_models").mkdir(parents=True)
    (settings.comfyui_models / "diffusion_models" / "a.safetensors").write_bytes(b"x")    # shared, there already
    found = tf.resolve("video_generation", catalog, settings, lambda folder: tf.Machine(8.0, 16, 31.5))
    assert (found.kind, found.option.id) == (tf.FREE_FIT, "small")       # 1 GB to fetch leaves 30.5 GB
    full = tf.resolve("video_generation", catalog, tf.Settings(comfyui_models=tmp_path / "empty"),
                      lambda folder: tf.Machine(8.0, 16, 31.5))
    assert full.kind == tf.NO_FIT                                           # all 4 GB would leave 27.5 GB


def test_no_free_option_lists_the_paid_ones(tmp_path):
    catalog, settings = setup(tmp_path)
    found = tf.resolve("music", catalog, settings, lambda folder: LAPTOP)
    assert found.kind == tf.NONE
    assert found.note("music") == ("no free option for music in config/tool_catalog.yaml. "
                                   "Paid: songs (a song API, per song)")
    assert tf.resolve("speech", catalog, settings, lambda folder: LAPTOP).paid == []


def test_fits_checks_gpu_ram_and_disk():
    option = tf.Option(id="x", what="", free=True, needs={"vram_gb": 8, "ram_gb": 32, "disk_gb": 10})
    assert tf.fits(option, tf.Machine(7.9, 64, 100), 30) == []           # an 8 GB card reports a bit under
    assert tf.fits(option, tf.Machine(6, 16, 35), 30) == [
        "needs 8 GB of GPU memory, this one has 6", "needs 32 GB of RAM, this machine has 16",
        "10 GB would leave 25 GB free, under the 30 GB kept free"]
    assert "install folder isn't set" in tf.fits(option, tf.Machine(8, 64, None), 30)[0]


def test_settings_load_with_defaults(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text("tool_install:\n  comfyui_models: ~/models\n  min_free_gb: 50\n", encoding="utf-8")
    settings = tf.load_settings(path)
    assert settings.comfyui_models == Path.home() / "models"
    assert (settings.tools_root, settings.min_free_gb) == (None, 50)
    assert tf.load_settings(tmp_path / "none.yaml").min_free_gb == 30


def test_free_disk_is_read_at_the_nearest_existing_folder(tmp_path):
    assert tf._free_gb(tmp_path / "not" / "yet") > 0
    assert tf._free_gb(None) is None


def test_the_shipped_catalog_loads_and_names_planner_capabilities():
    from app.planner import load_config
    catalog = tf.load_catalog(ROOT / "config" / "tool_catalog.yaml")
    capabilities = load_config(ROOT / "config" / "planner.yaml").capabilities
    assert set(catalog) <= set(capabilities)
    for options in catalog.values():
        for option in options:
            assert option.what and (option.cost if not option.free else option.becomes and option.files)
            assert all(f.get("url", "").startswith("https://") and f.get("to") for f in option.files)


def test_installed_files_without_their_workflow_say_so(tmp_path):
    catalog, settings = setup(tmp_path)
    for name in ("diffusion_models/a.safetensors", "vae/b.safetensors"):
        (settings.comfyui_models / name).parent.mkdir(parents=True, exist_ok=True)
        (settings.comfyui_models / name).write_bytes(b"x")
    found = tf.resolve("video_generation", catalog, settings, lambda folder: LAPTOP, lambda name: False)
    assert found.missing_workflow == "small"
    assert "model files are in place, but its workflow small isn't" in found.note("video_generation")
    assert tf.workflow_of(tf.Option(id="x", what="", free=True, becomes="ollama model=x")) == ""


def test_bad_numbers_are_ignored_and_a_bad_reserve_is_30(tmp_path):
    path = tmp_path / "settings.yaml"
    for reserve in (".nan", "-5", ".inf", "lots"):
        path.write_text(f"tool_install:\n  min_free_gb: {reserve}\n", encoding="utf-8")
        assert tf.load_settings(path).min_free_gb == 30, reserve
    option = tf.Option(id="x", what="", free=True, needs={"vram_gb": ".nan", "disk_gb": -50})
    assert option.size_gb == 0 and tf.fits(option, tf.Machine(None, 8, 100), 30) == []


def test_a_ram_need_that_cant_be_checked_doesnt_pass():
    option = tf.Option(id="x", what="", free=True, needs={"ram_gb": 32})
    assert tf.fits(option, tf.Machine(8, None, 100), 30) == [
        "needs 32 GB of RAM, and this machine's RAM couldn't be read"]


TWO = """
music:
  free:
    - {id: first, what: a, method: comfy_models, becomes: comfyui workflow=one,
       files: [{url: "https://x/1", to: checkpoints/one.safetensors, size_gb: 1}]}
    - {id: second, what: b, method: comfy_models, becomes: comfyui workflow=two,
       files: [{url: "https://x/2", to: checkpoints/two.safetensors, size_gb: 1}]}
    - {id: third, what: c, method: comfy_models, becomes: comfyui workflow=three, not_ready: saves images only,
       files: [{url: "https://x/3", to: checkpoints/three.safetensors, size_gb: 1}]}
"""


def _install_all(settings):
    (settings.comfyui_models / "checkpoints").mkdir(parents=True)
    for name in ("one", "two", "three"):
        (settings.comfyui_models / "checkpoints" / f"{name}.safetensors").write_bytes(b"x")


def test_an_installed_option_the_hub_can_run_is_preferred(tmp_path):
    catalog, settings = setup(tmp_path, TWO)
    _install_all(settings)
    found = tf.resolve("music", catalog, settings, lambda folder: LAPTOP, lambda name: name == "two")
    assert (found.option.id, found.missing_workflow) == ("second", "")
    found = tf.resolve("music", catalog, settings, lambda folder: LAPTOP, lambda name: name == "three")
    assert (found.option.id, found.missing_workflow) == ("first", "one")


def test_an_installed_option_that_isnt_ready_says_why(tmp_path):
    catalog, settings = setup(tmp_path, TWO)
    _install_all(settings)
    catalog["music"] = catalog["music"][2:]
    note = tf.resolve("music", catalog, settings, lambda folder: LAPTOP).note("music")
    assert note == "third's model files are in place, but the hub can't run it yet: saves images only"


def test_a_path_that_cant_be_read_is_not_installed(tmp_path, monkeypatch):
    catalog, settings = setup(tmp_path, TWO)

    def refuse(self):
        raise PermissionError("no")
    monkeypatch.setattr(Path, "is_file", refuse)
    assert not tf.installed(catalog["music"][0], settings)


def test_relative_install_folders_are_under_the_repo(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text("tool_install:\n  tools_root: data/hub-tools\n", encoding="utf-8")
    assert tf.load_settings(path).tools_root == ROOT / "data" / "hub-tools"
