"""Upgrade a v1 registry and real switch-as-light helpers in an isolated HA Core."""

from types import MappingProxyType
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntry, ConfigEntries, ConfigEntryState
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

import test_integration as fixture


MAC = "14:33:5c:00:00:08"
HOST = "192.0.2.30"
DOMAIN = fixture.DOMAIN


class MigrationTest(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixture.IntegrationTest.asyncSetUp(self)
        self.hosts[HOST] = fixture.Module(MAC, "2R1H", {0: True, 1: False})
        fixture.IntegrationTest.remember(self, MAC, HOST)
        self.registry = er.async_get(self.hass)
        self.area = ar.async_get(self.hass).async_create("Kitchen").id
        self.cello = ConfigEntry(
            domain=DOMAIN, title="Old Cello", version=1, minor_version=2,
            unique_id=MAC, source="dhcp", data={"host": HOST, "mac": MAC, "model": "2R1H"},
            discovery_keys=MappingProxyType({}), subentries_data=[], options={},
        )
        # Restore the persisted v1 entry and its registry rows before HA sets it up.
        with patch.object(ConfigEntries, "async_setup", new=AsyncMock()):
            await self.hass.config_entries.async_add(self.cello)
        self.device = dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.cello.entry_id, identifiers={(DOMAIN, MAC)}, name="Old Cello",
        )

    def old_row(self, domain, suffix, **kwargs):
        return self.registry.async_get_or_create(
            domain, DOMAIN, f"{MAC.replace(':', '')}_{suffix}",
            config_entry=self.cello, device_id=self.device.id, suggested_object_id=suffix, **kwargs,
        )

    async def helper(self, source, *, target_domain="light", invert=False, use_uuid=False):
        helper = ConfigEntry(
            domain="switch_as_x", title="Existing light", version=1, minor_version=1, unique_id=None,
            source="user", data={}, discovery_keys=MappingProxyType({}), subentries_data=[],
            options={"entity_id": source.id if use_uuid else source.entity_id, "target_domain": target_domain, "invert": invert},
        )
        await self.hass.config_entries.async_add(helper)
        await self.hass.async_block_till_done()
        self.assertEqual(helper.state, ConfigEntryState.LOADED)
        wrapper, = er.async_entries_for_config_entry(self.registry, helper.entry_id)
        self.assertEqual(wrapper.domain, target_domain)
        return helper, wrapper

    async def test_adopts_existing_light_and_preserves_user_settings(self):
        source = self.old_row("switch", "relais_0")
        spare = self.old_row("switch", "relais_1", disabled_by=er.RegistryEntryDisabler.USER)
        self.registry.async_update_entity(spare.entity_id, name="Spare lamp", area_id=self.area)
        helper, light = await self.helper(source, use_uuid=True)
        light = self.registry.async_update_entity(
            light.entity_id, new_entity_id="light.kitchen_ceiling", name="Kitchen ceiling",
            area_id=self.area, icon="mdi:ceiling-light", aliases=["Kitchen lamp"],
        )
        old_buttons = [self.old_row("button", "central_" + c).entity_id for c in ("alloff", "allup", "alldown")]
        old_buttons += [self.old_row("button", f"shutter_0_{d}").entity_id for d in ("up", "down")]
        unrelated = self.old_row("button", "unrelated_control")

        await self.hass.config_entries.async_setup(self.cello.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(self.cello.state, ConfigEntryState.LOADED)
        self.assertEqual(self.cello.minor_version, 4)
        for attempt in range(2):
            with self.subTest(reload=attempt):
                adopted = self.registry.async_get(light.entity_id)
                self.assertEqual(adopted.id, light.id)
                self.assertEqual(adopted.unique_id, source.unique_id)
                self.assertEqual(adopted.platform, DOMAIN)
                self.assertEqual(adopted.config_entry_id, self.cello.entry_id)
                self.assertEqual(adopted.device_id, self.device.id)
                self.assertEqual(adopted.name, "Kitchen ceiling")
                self.assertEqual(adopted.area_id, self.area)
                self.assertEqual(adopted.icon, "mdi:ceiling-light")
                self.assertIn("Kitchen lamp", adopted.aliases)
                self.assertEqual(self.hass.states.get(light.entity_id).state, "on")
                self.assertIsNone(self.hass.config_entries.async_get_entry(helper.entry_id))
                self.assertIsNone(self.registry.async_get(source.entity_id))
                self.assertIsNone(self.registry.async_get(spare.entity_id))
                migrated_spare = self.registry.async_get("light.relais_1")
                self.assertEqual(migrated_spare.disabled_by, er.RegistryEntryDisabler.USER)
                self.assertEqual(migrated_spare.name, "Spare lamp")
                self.assertEqual(migrated_spare.area_id, self.area)
                self.assertEqual(self.registry.async_get(unrelated.entity_id).id, unrelated.id)
                for entity_id in old_buttons:
                    self.assertIsNone(self.registry.async_get(entity_id))
                for command in ("alloff", "allup", "alldown"):
                    central_id = self.registry.async_get_entity_id("switch", DOMAIN, MAC.replace(":", "") + "_central_" + command)
                    self.assertEqual(self.registry.async_get(central_id).disabled_by, er.RegistryEntryDisabler.INTEGRATION)
            if not attempt:
                self.assertTrue(await self.hass.config_entries.async_reload(self.cello.entry_id))
        self.assertFalse([url for _, url in self.calls if url.query])

    async def test_existing_night_light_is_disabled_only_once(self):
        self.hass.config_entries.async_update_entry(self.cello, minor_version=3)
        self.hosts[HOST].dimmers = {0: 15, 1: 30}
        dimmer = self.old_row("light", "dimmer_0")
        night_light = self.old_row("light", "dimmer_1")
        self.registry.async_update_entity(night_light.entity_id, name="Reading light")

        self.assertTrue(await self.hass.config_entries.async_setup(self.cello.entry_id))
        self.assertEqual(self.cello.minor_version, 4)
        self.assertIsNone(self.registry.async_get(dimmer.entity_id).disabled_by)
        self.assertEqual(self.hass.states.get(dimmer.entity_id).state, "on")
        self.assertEqual(self.registry.async_get(night_light.entity_id).disabled_by, er.RegistryEntryDisabler.INTEGRATION)
        self.assertIsNone(self.hass.states.get(night_light.entity_id))

        self.registry.async_update_entity(night_light.entity_id, disabled_by=None)
        self.assertTrue(await self.hass.config_entries.async_reload(self.cello.entry_id))
        self.assertEqual(self.registry.async_get(night_light.entity_id).id, night_light.id)
        self.assertEqual(self.registry.async_get(night_light.entity_id).name, "Reading light")
        self.assertEqual(self.hass.states.get(night_light.entity_id).state, "on")
        self.assertFalse([url for _, url in self.calls if url.query])

    async def test_inverted_helper_retains_its_source_and_its_meaning(self):
        source = self.old_row("switch", "relais_0")
        helper, cover = await self.helper(source, target_domain="cover", invert=True)
        for setup in (self.hass.config_entries.async_setup, self.hass.config_entries.async_reload):
            self.assertTrue(await setup(self.cello.entry_id))
            await self.hass.async_block_till_done()
            self.assertEqual(self.registry.async_get(source.entity_id).id, source.id)
            self.assertEqual(self.registry.async_get(cover.entity_id).config_entry_id, helper.entry_id)
            self.assertEqual(self.registry.async_get(cover.entity_id).id, cover.id)
            self.assertEqual(self.hass.states.get(source.entity_id).state, "on")
            self.assertEqual(self.hass.states.get(cover.entity_id).state, "closed")
            native = self.registry.async_get_entity_id("light", DOMAIN, source.unique_id)
            self.assertEqual(self.hass.states.get(native).state, "on")
        await self.hass.services.async_call("cover", "open_cover", {"entity_id": cover.entity_id}, blocking=True)
        self.assertEqual(self.hosts[HOST].relays[0], False)
        self.assertEqual([url.query_string for _, url in self.calls if url.query], ["relais_0=off"])
