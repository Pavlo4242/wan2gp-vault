"""WanGP-2 Media Vault plugin: fast SQLite-indexed web gallery embedded at /vault/."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import gradio as gr

from shared.utils.plugins import WAN2GPPlugin

WEB_PATH = "/vault"
TAB_ID = "vault_tab"
PLUGIN_NAME = "Media Vault"


GENERATOR_BRIDGE = r"""
window.addEventListener("message", event => {
  if (event.origin !== location.origin || event.data?.wangpVault !== "generator" || typeof event.data.path !== "string") return;
  const root = window.gradioApp ? window.gradioApp() : document;
  const input = root.querySelector("#vault_generator_path textarea, #vault_generator_path input");
  const button = root.querySelector("#vault_generator_load button, button#vault_generator_load, #vault_generator_load");
  if (!input || !button) return;
  input.value = event.data.path;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  setTimeout(() => button.click(), 50);
});
"""


class MediaVaultPlugin(WAN2GPPlugin):
    def __init__(self):
        super().__init__()
        self.name = PLUGIN_NAME
        self.version = "0.1.0"
        self.description = (
            "Fast SQLite-indexed gallery for images, videos, and audio with instant "
            "prompt/seed inspection, field-selective reuse, A/B diff, rename, and Recycle Bin delete."
        )
        self._lock = threading.Lock()
        self._vault = None

    def setup_ui(self):
        for name in (
            "server_config",
            "load_settings_from_file",
            "get_state_model_type",
            "get_model_settings",
            "set_model_settings",
            "get_default_settings",
            "switch_to_model",
            "update_loras_url_cache",
            "get_lora_dir",
            "model_types",
        ):
            self.request_global(name)
        for name in ("state", "main_tabs", "refresh_form_trigger", "model_choice_target"):
            self.request_component(name)
        self.add_custom_js(GENERATOR_BRIDGE)
        self.add_tab(tab_id=TAB_ID, label=PLUGIN_NAME, component_constructor=self.create_ui)
        self.register_web_app(WEB_PATH, self.create_web_app)

    def _app_root(self) -> Path:
        return Path(__file__).resolve().parents[2]

    def _default_output_roots(self) -> list[Path]:
        cfg = getattr(self, "server_config", None) or {}
        app_root = self._app_root()
        candidates = [
            cfg.get("save_path", "outputs"),
            cfg.get("image_save_path", ""),
            cfg.get("audio_save_path", ""),
        ]
        roots: list[Path] = []
        seen: set[str] = set()
        for raw in candidates:
            if not raw:
                continue
            p = Path(str(raw))
            if not p.is_absolute():
                p = app_root / p
            norm = os.path.normcase(str(p.resolve()))
            if norm not in seen:
                seen.add(norm)
                roots.append(p.resolve())
        if not roots:
            roots.append((app_root / "outputs").resolve())
        return roots

    def _workspaces_root(self) -> Path | None:
        cfg = getattr(self, "server_config", None) or {}
        raw = cfg.get("workspaces_dir") or "outputs/mcp_workspaces"
        p = Path(str(raw))
        if not p.is_absolute():
            p = self._app_root() / p
        return p.resolve()

    @property
    def vault(self):
        with self._lock:
            if self._vault is None:
                from .vault_core import VaultCore

                cache_dir = Path(__file__).resolve().parent / ".vault_cache"
                self._vault = VaultCore(
                    cache_dir=cache_dir,
                    default_roots_fn=self._default_output_roots,
                    workspaces_dir=self._workspaces_root(),
                )
            return self._vault

    def create_web_app(self):
        from .api import create_app

        return create_app(self.vault, title=PLUGIN_NAME)

    def create_ui(self):
        gr.HTML(
            f"""<div class="wangp-addon-web-view">
  <iframe data-src=".{WEB_PATH}/?embedded=1" title="Media Vault" allow="fullscreen; clipboard-write" style="width:100%;height:calc(100vh - 150px);min-height:640px;border:0;background:#0e1015"></iframe>
</div>
""",
            padding=False,
        )
        path = gr.Textbox(visible=False, elem_id="vault_generator_path")
        load = gr.Button(visible=False, elem_id="vault_generator_load")
        load.click(
            fn=self.to_generator,
            inputs=[self.state, path],
            outputs=[self.refresh_form_trigger, self.model_choice_target],
            show_progress="hidden",
        ).then(
            fn=self._goto_media_tab,
            inputs=[self.state],
            outputs=[self.main_tabs],
            show_progress="hidden",
        )

    def _goto_media_tab(self, _state):
        return gr.Tabs(selected="media_gen")

    def to_generator(self, state, path):
        target = Path(str(path or "")).resolve()
        if not target.is_file():
            raise gr.Error("Media Vault: target file no longer exists.")

        # Case 1: partial field reuse staged by Media Vault (merges into current settings).
        if target.suffix.lower() == ".json" and self.vault.is_staging_path(target):
            data = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not data.get("_vault_partial"):
                raise gr.Error("Media Vault: invalid staged settings file.")
            fields = data.get("fields") or {}
            if not isinstance(fields, dict) or not fields:
                raise gr.Error("Media Vault: no fields selected to reuse.")

            current_model = self.get_state_model_type(state)
            requested_model = str(data.get("source_model_type") or "").strip()
            known_models = getattr(self, "model_types", None) or []
            switch_model = bool(data.get("switch_model")) and requested_model and (
                not known_models or requested_model in known_models
            )
            target_model = requested_model if switch_model else current_model
            if not target_model:
                raise gr.Error("Media Vault: no active model available in the generator.")

            base = self.get_model_settings(state, target_model)
            if base is None:
                base = self.get_default_settings(target_model)
            merged = dict(base) if isinstance(base, dict) else {}

            for key, val in fields.items():
                if key == "activated_loras" and isinstance(val, list) and val:
                    try:
                        lora_dir = self.get_lora_dir(target_model)
                        val = self.update_loras_url_cache(lora_dir, val)
                    except Exception:
                        pass
                merged[key] = val

            merged["client_id"] = ""
            self.set_model_settings(state, target_model, merged)

            groups_label = ", ".join(str(g) for g in (data.get("groups") or [])) or "selected fields"
            gr.Info(f"Applied {groups_label} from '{data.get('source_filename', 'media')}'.")

            if target_model == current_model:
                return str(time.time()), gr.update()
            state["ignore_save_form"] = True
            state["skip_resolution_transfer_on_model_switch"] = target_model
            return gr.update(), self.switch_to_model(target_model, False)[0]

        # Case 2: full settings reuse from a real media file inside an allowed vault root.
        if not self.vault.is_path_allowed(target):
            raise gr.Error("Media Vault: file is outside configured vault folders.")
        return self.load_settings_from_file(state, str(target))[:2]
