"""Offline unit tests for Enka portrait/metadata catalog matching and caching."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from openzenless.portraits import PortraitCatalog, PortraitStore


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

        self.assertIsNone(cat.lookup_character("Avatar_Female_Size02_Belle"))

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


if __name__ == "__main__":
    unittest.main()
