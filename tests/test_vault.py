"""Unit and API tests for the wan2gp-vault plugin."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))
if str(PLUGIN_DIR.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR.parent))

# Load hyphenated plugin folder as a proper Python package for relative imports.
import types


def _load_vault_pkg():
    pkg_name = "wan2gp_vault_testpkg"
    if pkg_name in sys.modules:
        return sys.modules[pkg_name]
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(PLUGIN_DIR)]
    sys.modules[pkg_name] = pkg
    for mod_name in ("metadata_reader", "vault_core", "api", "plugin"):
        spec = importlib.util.spec_from_file_location(f"{pkg_name}.{mod_name}", PLUGIN_DIR / f"{mod_name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[f"{pkg_name}.{mod_name}"] = mod
        spec.loader.exec_module(mod)
    return pkg


vault_pkg = _load_vault_pkg()
metadata_reader = sys.modules["wan2gp_vault_testpkg.metadata_reader"]
vault_core = sys.modules["wan2gp_vault_testpkg.vault_core"]
vault_api = sys.modules["wan2gp_vault_testpkg.api"]

from fastapi.testclient import TestClient
from PIL import Image


class VaultCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vault_test_"))
        self.out_dir = self.tmp / "outputs"
        self.extra_dir = self.tmp / "extra"
        self.cache_dir = self.tmp / "cache"
        self.out_dir.mkdir()
        self.extra_dir.mkdir()

        self.recycled: list[str] = []

        def fake_recycle(paths: list[str]):
            deleted = []
            for p in paths:
                if os.path.exists(p):
                    os.remove(p)
                self.recycled.append(p)
                deleted.append(p)
            return deleted, []

        self.vault = vault_core.VaultCore(
            cache_dir=self.cache_dir,
            default_roots_fn=lambda: [self.out_dir],
            recycle_fn=fake_recycle,
        )

        # Create image + sidecar JSON fixture.
        self.img_path = self.out_dir / "hero_shot.png"
        Image.new("RGB", (64, 48), (40, 120, 200)).save(self.img_path)
        self.sidecar_path = self.out_dir / "hero_shot.json"
        self.sidecar_path.write_text(
            json.dumps(
                {
                    "type": "WanGP v22 - Test Model",
                    "model_type": "flux_test",
                    "prompt": "a moody neon alley in rain",
                    "alt_prompt": "blurry, watermark",
                    "seed": 123456,
                    "resolution": "1024x768",
                    "num_inference_steps": 28,
                    "guidance_scale": 4.5,
                    "activated_loras": ["cinematic_v2.safetensors"],
                    "loras_multipliers": "0.75",
                    "custom_settings": {"grain": 0.2},
                }
            ),
            encoding="utf-8",
        )

        # Create a second image with no metadata.
        self.plain_path = self.out_dir / "plain.jpg"
        Image.new("RGB", (32, 32), (200, 90, 50)).save(self.plain_path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_incremental_scan_and_fts_search(self):
        s1 = self.vault.scan_now()
        self.assertEqual(s1["added"], 2)
        self.assertEqual(s1["updated"], 0)
        self.assertEqual(s1["removed"], 0)

        # Second scan skips unchanged files completely.
        s2 = self.vault.scan_now()
        self.assertEqual(s2["added"], 0)
        self.assertEqual(s2["updated"], 0)
        self.assertEqual(s2["total"], 0)

        res = self.vault.query_items(q="neon alley")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["items"][0]["filename"], "hero_shot.png")

        res_seed = self.vault.query_items(q="123456")
        self.assertEqual(res_seed["total"], 1)

        res_lora = self.vault.query_items(q="cinematic_v2")
        self.assertEqual(res_lora["total"], 1)

    def test_rename_moves_sidecar_and_blocks_traversal(self):
        self.vault.scan_now()
        item = self.vault.query_items(q="neon")["items"][0]

        with self.assertRaises(ValueError):
            self.vault.rename_item(item["id"], "../escape")
        with self.assertRaises(ValueError):
            self.vault.rename_item(item["id"], "bad:name*")

        renamed = self.vault.rename_item(item["id"], "rainy_street")
        self.assertEqual(renamed["filename"], "rainy_street.png")
        self.assertTrue((self.out_dir / "rainy_street.png").is_file())
        self.assertTrue((self.out_dir / "rainy_street.json").is_file())
        self.assertFalse(self.img_path.exists())
        self.assertFalse(self.sidecar_path.exists())

        # FTS should still find it under new filename and original prompt.
        self.assertEqual(self.vault.query_items(q="rainy_street")["total"], 1)
        self.assertEqual(self.vault.query_items(q="moody")["total"], 1)

    def test_selective_reuse_staging(self):
        self.vault.scan_now()
        item = self.vault.query_items(q="neon")["items"][0]

        full = self.vault.stage_reuse_payload(item["id"], ["all"])
        self.assertEqual(full["mode"], "full")
        self.assertEqual(Path(full["path"]).resolve(), self.img_path.resolve())

        partial = self.vault.stage_reuse_payload(item["id"], ["prompt", "seed", "loras"])
        self.assertEqual(partial["mode"], "partial")
        staged_path = Path(partial["path"])
        self.assertTrue(self.vault.is_staging_path(staged_path))
        payload = json.loads(staged_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["fields"]["prompt"], "a moody neon alley in rain")
        self.assertEqual(payload["fields"]["seed"], 123456)
        self.assertIn("activated_loras", payload["fields"])
        self.assertNotIn("num_inference_steps", payload["fields"])

    def test_custom_folder_and_recycle_delete(self):
        extra_img = self.extra_dir / "outside.png"
        Image.new("RGB", (24, 24), (10, 200, 10)).save(extra_img)

        self.vault.add_custom_folder(str(self.extra_dir))
        self.vault.scan_now()
        self.assertEqual(self.vault.query_items()["total"], 3)

        item = self.vault.query_items(q="neon")["items"][0]
        del_res = self.vault.delete_items([item["id"]])
        self.assertEqual(del_res["deleted_ids"], [item["id"]])
        self.assertFalse(self.img_path.exists())
        self.assertFalse(self.sidecar_path.exists())
        self.assertEqual(len(self.recycled), 2)

        self.vault.remove_custom_folder(str(self.extra_dir))
        self.assertEqual(self.vault.query_items()["total"], 1)

    def test_api_smoke_and_real_outputs_metadata(self):
        self.vault.scan_now()
        app = vault_api.create_app(self.vault, title="Media Vault Test")
        with TestClient(app) as client:
            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(client.get("/assets/js/app.js").status_code, 200)
            self.assertEqual(client.get("/assets/../../plugin.py").status_code, 404)

            items_res = client.get("/api/items?q=neon")
            self.assertEqual(items_res.status_code, 200)
            data = items_res.json()
            self.assertEqual(data["total"], 1)
            item_id = data["items"][0]["id"]

            thumb_res = client.get(f"/api/items/{item_id}/thumb")
            self.assertEqual(thumb_res.status_code, 200)
            self.assertEqual(thumb_res.headers["content-type"], "image/webp")
            self.assertIn("immutable", thumb_res.headers["cache-control"])

            cur_res = client.patch(f"/api/items/{item_id}/curation", json={"rating": 5, "pinned": True, "tags": ["keeper"]})
            self.assertEqual(cur_res.status_code, 200)
            self.assertEqual(cur_res.json()["rating"], 5)
            self.assertEqual(client.get("/api/items?q=keeper").json()["total"], 1)

    def test_real_outputs_sample_metadata(self):
        real_outputs = APP_ROOT / "outputs"
        if not real_outputs.is_dir():
            self.skipTest("No real app/outputs folder found")
        for ext in (".jpg", ".mp4", ".wav"):
            matches = list(real_outputs.glob(f"*{ext}"))
            if not matches:
                continue
            raw = metadata_reader.read_raw_metadata(str(matches[0]))
            norm = metadata_reader.normalize_metadata(raw)
            self.assertTrue(norm["has_metadata"], f"Expected metadata in {matches[0].name}")
            self.assertTrue(norm["prompt"], f"Expected prompt in {matches[0].name}")

    def test_extract_frame_real_video(self):
        real_outputs = APP_ROOT / "outputs"
        videos = sorted(real_outputs.glob("*.mp4")) if real_outputs.is_dir() else []
        if not videos:
            self.skipTest("No real .mp4 found")
        sample = self.out_dir / "clip.mp4"
        shutil.copy2(videos[0], sample)
        self.vault.scan_now()
        vid = self.vault.query_items(kind="video")["items"][0]

        png_bytes, fname = self.vault.render_frame_png_bytes(vid["id"], 0.5)
        self.assertTrue(png_bytes.startswith(b"\x89PNG"), "Expected PNG header")
        self.assertTrue(fname.endswith(".png"))

        saved = self.vault.extract_frame_to_disk(vid["id"], 0.5)
        self.assertTrue(Path(saved["path"]).is_file())
        self.assertIsNotNone(saved["item"])
        self.assertEqual(saved["item"]["kind"], "image")

        # Extracting again at same timestamp must not overwrite existing PNG.
        saved2 = self.vault.extract_frame_to_disk(vid["id"], 0.5)
        self.assertNotEqual(saved["path"], saved2["path"])
        self.assertTrue(Path(saved2["path"]).is_file())

        # API smoke test for /frame download endpoint.
        app = vault_api.create_app(self.vault, title="Media Vault Test")
        with TestClient(app) as client:
            r = client.get(f"/api/items/{vid['id']}/frame?t=0.5&download=1")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers["content-type"], "image/png")
            self.assertIn("attachment;", r.headers.get("content-disposition", ""))

    def test_trim_clip_real_video(self):
        real_outputs = APP_ROOT / "outputs"
        videos = sorted(real_outputs.glob("*.mp4")) if real_outputs.is_dir() else []
        if not videos:
            self.skipTest("No real .mp4 found")
        sample = self.out_dir / "clip.mp4"
        shutil.copy2(videos[0], sample)
        self.vault.scan_now()
        vid = self.vault.query_items(kind="video")["items"][0]

        with self.assertRaises(ValueError):
            self.vault.trim_clip_to_disk(vid["id"], 2.0, 1.0)

        saved = self.vault.trim_clip_to_disk(vid["id"], 0.5, 2.0)
        out_path = Path(saved["path"])
        self.assertTrue(out_path.is_file())
        self.assertIsNotNone(saved["item"])
        self.assertEqual(saved["item"]["kind"], "video")
        self.assertAlmostEqual(saved["item"]["duration_s"], 1.5, places=1)
        if vid["has_metadata"]:
            self.assertTrue(saved["item"]["has_metadata"], "Trimmed clip should preserve metadata")

        # Repeat trim must not overwrite existing output.
        saved2 = self.vault.trim_clip_to_disk(vid["id"], 0.5, 2.0)
        self.assertNotEqual(saved["path"], saved2["path"])
        self.assertTrue(Path(saved2["path"]).is_file())

        # API smoke test for /trim POST and GET download endpoints.
        app = vault_api.create_app(self.vault, title="Media Vault Test")
        with TestClient(app) as client:
            r_dl = client.get(f"/api/items/{vid['id']}/trim?start=0.5&end=1.5")
            self.assertEqual(r_dl.status_code, 200)
            self.assertIn("attachment;", r_dl.headers.get("content-disposition", ""))
            self.assertGreater(len(r_dl.content), 1000)


if __name__ == "__main__":
    unittest.main()
