"""Offline unit tests for Enka portrait/metadata catalog matching and caching."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from openzenless.portraits import ENKA_IMG_BASE, PortraitCatalog, PortraitStore


SAMPLE_AVATARS = {
    "1011": {
        "Name": "Avatar_Female_Size02_Anbi",
        "Rarity": 3,
        "ProfessionType": "Stun",
        "ElementTypes": ["Elec"],
        "Image": "/ui/zzz/IconRole01.png",
        "CircleIcon": "/ui/zzz/IconRoleCircle01.png",
        "WeaponId": 13101,
        "Colors": {"Accent": "#aece32", "Mindscape": "#dcfa22"},
        "BaseProps": {"11101": 603, "12101": 95, "13101": 49, "12201": 118},
    },
    "1501": {
        "Name": "Avatar_Female_Size01_Aria",
        "Rarity": 4,
        "ProfessionType": "Anomaly",
        "ElementTypes": ["Ether"],
        "Image": "/ui/zzz/IconRole57.png",
        "CircleIcon": "/ui/zzz/IconRoleCircle57.png",
        "WeaponId": 14150,
        "Colors": {"Mindscape": "#e879f9"},
        "BaseProps": {"11101": 710, "12101": 115, "13101": 60, "12201": 94},
    },
    "1581": {
        "Name": "Avatar_Female_Size02_Remielle",
        "Rarity": 4,
        "ProfessionType": "Anomaly",
        "ElementTypes": ["Lumen"],
        "Image": "/ui/zzz/IconRole67.png",
        "CircleIcon": "/ui/zzz/IconRoleCircle67.png",
        "Colors": {"Mindscape": "#fde047"},
        "BaseProps": {"11101": 720, "12101": 120, "13101": 58, "12201": 92},
    },
}

SAMPLE_WEAPONS = {
    "14140": {
        "ItemName": "Item_Weapon_S_1401_Name",
        "Rarity": 4,
        "ProfessionType": "Anomaly",
        "ImagePath": "/ui/zzz/Weapon_S_1401.png",
    }
}


class TestPortraits(unittest.TestCase):
    def test_character_exact_stem_and_prefix_matching(self):
        cat = PortraitCatalog(SAMPLE_AVATARS, SAMPLE_WEAPONS)
        anby = cat.lookup_character("Avatar_Female_Size02_Anbi")
        self.assertIsNotNone(anby)
        self.assertEqual(anby["rank"], "A")
        self.assertEqual(anby["element"], "Electric")
        self.assertEqual(anby["specialty"], "Stun")
        self.assertEqual(anby["accent"], "#dcfa22")
        self.assertEqual(anby["circle_url"], "https://enka.network/ui/zzz/IconRoleCircle01.png")
        self.assertEqual(anby["base_stats"]["atk"], 95)

        # Prefix stem aliases (AriaIdol -> Aria, RemielleOrigin -> Remielle)
        aria = cat.lookup_character("Avatar_Female_Size01_AriaIdol")
        self.assertIsNotNone(aria)
        self.assertEqual(aria["rank"], "S")
        self.assertEqual(aria["element"], "Ether")
        self.assertTrue(aria["circle_url"].endswith("IconRoleCircle57.png"))

        rem = cat.lookup_character("Avatar_Female_Size02_RemielleOrigin")
        self.assertIsNotNone(rem)
        self.assertEqual(rem["element"], "Lumen")

        self.assertIsNone(cat.lookup_character("Avatar_Female_Size02_NonExistentAgent"))

    def test_weapon_lookup_and_local_disk_cache(self):
        cat = PortraitCatalog(SAMPLE_AVATARS, SAMPLE_WEAPONS)
        w = cat.lookup_weapon("Weapon_S_1401")
        self.assertIsNotNone(w)
        self.assertEqual(w["rank"], "S")
        self.assertEqual(w["specialty"], "Anomaly")
        self.assertEqual(w["icon_url"], "https://enka.network/ui/zzz/Weapon_S_1401.png")
        self.assertIsNone(cat.lookup_weapon("Weapon_Unknown_9999"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "avatars.json").write_text(json.dumps(SAMPLE_AVATARS), encoding="utf-8")
            (root / "weapons.json").write_text(json.dumps(SAMPLE_WEAPONS), encoding="utf-8")
            (root / "img").mkdir()
            (root / "img" / "IconRoleCircle01.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)

            store = PortraitStore(cache_dir=root)
            loaded = store.load_cached_catalog()
            self.assertFalse(loaded.is_empty)
            self.assertIsNotNone(loaded.lookup_character("Avatar_Female_Size02_Anbi"))
            cached_png = store.get_cached_image_path("https://enka.network/ui/zzz/IconRoleCircle01.png")
            self.assertIsNotNone(cached_png)
            self.assertEqual(cached_png.name, "IconRoleCircle01.png")

    def test_local_ingame_icon_fallbacks(self):
        cat = PortraitCatalog(SAMPLE_AVATARS, SAMPLE_WEAPONS)
        expected = {
            "Avatar_Female_Size02_Belle": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleGeneralBell.png",
            "Avatar_Female_Size02_BelleSuibianguan": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleGeneralBell.png",
            "Avatar_Male_Size01_Wise": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleGeneralWise.png",
            "Avatar_Male_Size01_WiseSwimwear": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleGeneralWise.png",
            "Avatar_Female_Size03_Sunbringer": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleCircle1601.png",
            "Avatar_Female_Size03_SunbringerMoonlit": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleCircle1601_01.png",
            "Avatar_Female_Size02_Lindverne": "local://IconRoleCircle1602.png",
            "Avatar_Female_Size02_LindverneMoonlit": "local://IconRoleCircle1602_01.png",
            "Avatar_Female_Size01_CampusLead": "local://IconRoleCircle1603.png",
            "Avatar_Female_Size01_CampusLeadMoonlit": "local://IconRoleCircle1603_01.png",
            "Avatar_Female_Size03_Kafka": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleCircle1651.png",
            "Avatar_Female_Size02_Robin": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleCircle1661.png",
            "Avatar_Female_Size02_RobinCosmic": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleCircle1661_01.png",
            "Avatar_Female_Size03_Misty": "bundled://misty_storyteller.png",
        }
        for cid, exp_url in expected.items():
            meta = cat.lookup_character(cid)
            self.assertIsNotNone(meta, cid)
            self.assertEqual(meta["circle_url"], exp_url, cid)

        sb = cat.lookup_character("Avatar_Female_Size03_Sunbringer")
        self.assertEqual(sb["rank"], "S")
        self.assertEqual(sb["element"], "Genesis Flare")
        self.assertEqual(sb["specialty"], "Armorer")

        for wid, exp_icon in (
            ("Weapon_S_1601", "local://Weapon_S_1601.png"),
            ("Weapon_S_1651", "local://Weapon_S_1651.png"),
            ("Weapon_S_1661", "local://Weapon_S_1661.png"),
        ):
            wm = cat.lookup_weapon(wid)
            self.assertIsNotNone(wm, wid)
            self.assertEqual(wm["icon_url"], exp_icon, wid)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "local").mkdir()
            png_stub = root / "local" / "IconRoleCircle1601.png"
            png_stub.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
            store = PortraitStore(cache_dir=root)
            resolved = store.get_cached_image_path("local://IconRoleCircle1601.png")
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved, png_stub)
            # HTTPS Enka URLs reuse matching extracted files in local/
            self.assertEqual(store.get_cached_image_path(f"{ENKA_IMG_BASE}/ui/zzz/IconRoleCircle1601.png"), png_stub)
            self.assertIsNone(store.get_cached_image_path("local://MissingIcon.png"))
            bundled = store.get_cached_image_path("bundled://misty_storyteller.png")
            self.assertIsNotNone(bundled)
            self.assertTrue(bundled.is_file())
            self.assertTrue(
                PortraitStore._cdn_fallback_for_icon("IconRoleCircle1602.png").endswith("IconInterKnotRole1602.png")
            )
            self.assertTrue(
                PortraitStore._cdn_fallback_for_icon("IconRoleCircle1603.png").endswith("IconInterKnotRole1603.png")
            )

    def test_companion_and_weapon_child_portrait_inheritance(self):
        avatars = {
            **SAMPLE_AVATARS,
            "1541": {"Name": "Avatar_Female_Size01_Azural", "Rarity": 4, "CircleIcon": "/ui/zzz/IconRoleCircle54.png"},
            "1611": {"Name": "Avatar_Female_Size02_Claret", "Rarity": 4, "CircleIcon": "/ui/zzz/IconRoleCircle1611.png"},
            "1181": {"Name": "Avatar_Female_Size03_Rina", "Rarity": 4, "CircleIcon": "/ui/zzz/IconRoleCircle22.png"},
            "1411": {"Name": "Avatar_Female_Size02_Yuzuha", "Rarity": 4, "CircleIcon": "/ui/zzz/IconRoleCircle47.png"},
        }
        cat = PortraitCatalog(avatars, SAMPLE_WEAPONS)
        cases = {
            "Avatar_Female_Size02_Claret_Weapon": "IconRoleCircle1611.png",
            "Avatar_Female_Size01_Azural_Hand_L": "IconRoleCircle54.png",
            "Avatar_Female_Size03_Rina_Anastacia": "IconRoleCircle22.png",
            "Avatar_Female_Size02_Yuzuha_Kuriaki_Swimwear": "IconRoleCircle47.png",
        }
        for cid, fname in cases.items():
            meta = cat.lookup_character(cid)
            self.assertIsNotNone(meta, cid)
            self.assertTrue(meta["circle_url"].endswith(fname), (cid, meta))


if __name__ == "__main__":
    unittest.main()
