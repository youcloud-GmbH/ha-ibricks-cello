"""Upgrade a v1 registry and real switch-as-light helpers in an isolated HA Core."""

from types import MappingProxyType
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntry, ConfigEntries, ConfigEntryDisabler, ConfigEntryState
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

import test_integration as fixture


MAC = "14:33:5c:00:00:08"
HOST = "192.0.2.30"
DOMAIN = fixture.DOMAIN


class MigrationFixture:
    """Set up genuine legacy rows, Cello entries and Switch as X helpers."""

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


class MigrationTest(MigrationFixture, IsolatedAsyncioTestCase):
    async def test_preserves_light_helper_and_migrates_only_cello_entities(self):
        source = self.old_row("switch", "relais_0")
        source = self.registry.async_update_entity(
            source.entity_id, name="Kitchen circuit", icon="mdi:lightbulb", area_id=self.area,
            aliases=["Kitchen circuit alias"], labels={"circuit"},
        )
        self.registry.async_update_entity_options(source.entity_id, "conversation", {"should_expose": False})
        spare = self.old_row("switch", "relais_1", disabled_by=er.RegistryEntryDisabler.USER)
        self.registry.async_update_entity(spare.entity_id, name="Spare lamp", area_id=self.area)
        helper, light = await self.helper(source, use_uuid=True)
        light = self.registry.async_update_entity(light.entity_id, new_entity_id="light.kitchen_ceiling")
        await self.hass.async_block_till_done()
        light = self.registry.async_update_entity(
            light.entity_id, name="Kitchen ceiling",
            area_id=self.area, icon="mdi:ceiling-light", aliases=["Kitchen lamp"],
        )
        helper_options = dict(helper.options)
        unload = self.enterContext(
            patch.object(ConfigEntries, "async_unload", autospec=True, side_effect=ConfigEntries.async_unload)
        )
        old_buttons = [self.old_row("button", "central_" + c).entity_id for c in ("alloff", "allup", "alldown")]
        old_buttons += [self.old_row("button", f"shutter_0_{d}").entity_id for d in ("up", "down")]
        unrelated = self.old_row("button", "unrelated_control")

        await self.hass.config_entries.async_setup(self.cello.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(self.cello.state, ConfigEntryState.LOADED)
        self.assertEqual(self.cello.minor_version, 4)
        native_id = self.registry.async_get_entity_id("light", DOMAIN, source.unique_id)
        for attempt in range(2):
            with self.subTest(reload=attempt):
                self.assertIs(self.hass.config_entries.async_get_entry(helper.entry_id), helper)
                self.assertEqual(helper.state, ConfigEntryState.LOADED)
                self.assertEqual(helper.options, helper_options)
                wrapper, = er.async_entries_for_config_entry(self.registry, helper.entry_id)
                self.assertEqual((wrapper.id, wrapper.entity_id, wrapper.unique_id),
                                 (light.id, light.entity_id, light.unique_id))
                self.assertEqual(wrapper.platform, "switch_as_x")
                self.assertEqual(wrapper.name, "Kitchen ceiling")
                self.assertEqual(wrapper.icon, "mdi:ceiling-light")
                self.assertIn("Kitchen lamp", wrapper.aliases)
                self.assertEqual(self.registry.async_get(source.entity_id).id, source.id)
                self.assertEqual(self.hass.states.get(source.entity_id).state, "on")
                self.assertEqual(self.hass.states.get(light.entity_id).state, "on")
                native = self.registry.async_get(native_id)
                self.assertNotEqual(native.entity_id, light.entity_id)
                self.assertEqual(native.config_entry_id, self.cello.entry_id)
                self.assertEqual(native.device_id, self.device.id)
                self.assertEqual(native.name, "Updated native name" if attempt else "Kitchen circuit")
                self.assertEqual(native.icon, source.icon)
                self.assertEqual(native.area_id, self.area)
                self.assertEqual(native.aliases, source.aliases)
                self.assertEqual(native.labels, source.labels)
                self.assertEqual(native.options["conversation"], {"should_expose": False})
                self.assertEqual(self.hass.states.get(native_id).state, "on")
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
                self.registry.async_update_entity(native_id, name="Updated native name")
                self.assertTrue(await self.hass.config_entries.async_reload(self.cello.entry_id))
                await self.hass.async_block_till_done()
        self.assertNotIn(helper.entry_id, [call.args[1] if len(call.args) > 1 else call.kwargs.get("entry_id")
                                          for call in unload.await_args_list])
        self.assertFalse([url for _, url in self.calls if url.query])
        await self.hass.services.async_call("light", "turn_off", {"entity_id": light.entity_id}, blocking=True)
        await self.hass.async_block_till_done()
        self.assertFalse(self.hosts[HOST].relays[0])
        self.assertEqual([url.query_string for _, url in self.calls if url.query], ["relais_0=off"])
        for entity_id in (source.entity_id, native_id, light.entity_id):
            self.assertEqual(self.hass.states.get(entity_id).state, "off")

    async def test_keeps_empty_disabled_helper_when_native_light_already_exists(self):
        source = self.old_row("switch", "relais_0")
        native = self.old_row("light", "relais_0")
        helper = ConfigEntry(
            domain="switch_as_x", title="Disabled helper", version=1, minor_version=1, unique_id=None,
            source="user", data={}, discovery_keys=MappingProxyType({}), subentries_data=[],
            disabled_by=ConfigEntryDisabler.USER,
            options={"entity_id": source.entity_id, "target_domain": "light", "invert": False},
        )
        await self.hass.config_entries.async_add(helper)
        self.assertFalse(er.async_entries_for_config_entry(self.registry, helper.entry_id))
        self.assertTrue(await self.hass.config_entries.async_setup(self.cello.entry_id))
        self.assertIs(self.hass.config_entries.async_get_entry(helper.entry_id), helper)
        self.assertEqual(helper.disabled_by, ConfigEntryDisabler.USER)
        self.assertFalse(er.async_entries_for_config_entry(self.registry, helper.entry_id))
        self.assertEqual(self.registry.async_get(source.entity_id).id, source.id)
        self.assertEqual(self.registry.async_get(native.entity_id).id, native.id)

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
