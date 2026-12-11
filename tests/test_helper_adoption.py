"""Only a confirmed, named options-flow action may adopt a helper light."""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType

from test_migration import DOMAIN, HOST, MigrationFixture


class HelperAdoptionTest(MigrationFixture, IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.source = self.old_row("switch", "relais_0")
        self.helper_entry, light = await self.helper(self.source, use_uuid=True)
        self.light = self.registry.async_update_entity(
            light.entity_id, new_entity_id="light.kitchen_spot", name="Kitchen spot",
            area_id=self.area, icon="mdi:spotlight", aliases=["Spot"], labels={"kitchen"},
        )
        self.registry.async_update_entity_options(self.light.entity_id, "conversation", {"should_expose": False})
        other_source = self.old_row("switch", "relais_1")
        self.other_helper, self.other_light = await self.helper(other_source)
        self.assertTrue(await self.hass.config_entries.async_setup(self.cello.entry_id))
        await self.hass.async_block_till_done()
        self.native_id = self.registry.async_get_entity_id("light", DOMAIN, self.source.unique_id)
        self.assertNotEqual(self.native_id, self.light.entity_id)
        self.options = self.hass.config_entries.options

    async def preview(self):
        flow = await self.options.async_init(self.cello.entry_id)
        self.assertEqual(flow["step_id"], "init")
        flow = await self.options.async_configure(flow["flow_id"], {"helper": self.helper_entry.entry_id})
        self.assertEqual(flow["step_id"], "confirm")
        preview = " ".join(flow["description_placeholders"].values())
        for value in (self.helper_entry.title, self.light.entity_id, self.source.entity_id, self.native_id):
            self.assertIn(value, preview)
        self.assertIs(self.hass.config_entries.async_get_entry(self.helper_entry.entry_id), self.helper_entry)
        self.assertEqual(self.registry.async_get(self.light.entity_id).platform, "switch_as_x")
        return flow["flow_id"]

    async def test_decline_and_reload_preserve_both_lights(self):
        flow_id = await self.preview()
        result = await self.options.async_configure(flow_id, {"confirm": False})
        self.assertEqual((result["type"], result["reason"]), (FlowResultType.ABORT, "not_confirmed"))
        self.assertTrue(await self.hass.config_entries.async_reload(self.cello.entry_id))
        self.assertIs(self.hass.config_entries.async_get_entry(self.helper_entry.entry_id), self.helper_entry)
        self.assertEqual(self.helper_entry.state, ConfigEntryState.LOADED)
        self.assertEqual(self.registry.async_get(self.light.entity_id).platform, "switch_as_x")
        self.assertEqual(self.registry.async_get(self.native_id).config_entry_id, self.cello.entry_id)
        self.assertEqual(self.hass.states.get(self.source.entity_id).state, "on")
        self.assertFalse([url for _, url in self.calls if url.query])

    async def test_confirm_replaces_only_the_selected_helper_and_named_native_light(self):
        flow_id = await self.preview()
        result = await self.options.async_configure(flow_id, {"confirm": True})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        await self.hass.async_block_till_done()
        self.assertTrue(await self.hass.config_entries.async_reload(self.cello.entry_id))
        self.assertIsNone(self.hass.config_entries.async_get_entry(self.helper_entry.entry_id))
        self.assertIsNone(self.registry.async_get(self.native_id))
        self.assertIsNone(self.registry.async_get(self.source.entity_id))
        adopted = self.registry.async_get(self.light.entity_id)
        self.assertEqual(adopted.config_entry_id, self.cello.entry_id)
        self.assertEqual(adopted.device_id, self.device.id)
        self.assertEqual(adopted.platform, DOMAIN)
        self.assertEqual(adopted.unique_id, self.source.unique_id)
        self.assertEqual(adopted.id, self.light.id)
        self.assertEqual(adopted.name, self.light.name)
        self.assertEqual(adopted.area_id, self.light.area_id)
        self.assertEqual(adopted.icon, self.light.icon)
        self.assertEqual(adopted.aliases, self.light.aliases)
        self.assertEqual(adopted.labels, self.light.labels)
        self.assertEqual(adopted.options["conversation"], {"should_expose": False})
        self.assertEqual(self.registry.async_get(self.other_light.entity_id).platform, "switch_as_x")
        self.assertIs(self.hass.config_entries.async_get_entry(self.other_helper.entry_id), self.other_helper)
        self.assertEqual(self.hass.states.get(adopted.entity_id).state, "on")
        self.assertFalse([url for _, url in self.calls if url.query])
        await self.hass.services.async_call("light", "turn_off", {"entity_id": adopted.entity_id}, blocking=True)
        self.assertFalse(self.hosts[HOST].relays[0])
        self.assertEqual([url.query_string for _, url in self.calls if url.query], ["relais_0=off"])

    async def test_changed_helper_cannot_be_adopted_by_old_confirmation(self):
        flow_id = await self.preview()
        renamed = self.registry.async_update_entity(self.light.entity_id, new_entity_id="light.renamed")
        await self.hass.async_block_till_done()
        result = await self.options.async_configure(flow_id, {"confirm": True})
        self.assertEqual((result["type"], result["reason"]), (FlowResultType.ABORT, "selection_changed"))
        await self.hass.async_block_till_done()
        self.assertIs(self.hass.config_entries.async_get_entry(self.helper_entry.entry_id), self.helper_entry)
        self.assertEqual(self.registry.async_get(renamed.entity_id).platform, "switch_as_x")
        self.assertEqual(self.registry.async_get(renamed.entity_id).id, self.light.id)
        self.assertEqual(self.registry.async_get(self.native_id).unique_id, self.source.unique_id)
        self.assertFalse([url for _, url in self.calls if url.query])

    async def test_failed_helper_removal_restores_both_lights_and_allows_retry(self):
        native = self.registry.async_get(self.native_id)
        flow_id = await self.preview()
        with patch.object(
            self.hass.config_entries, "async_remove", side_effect=RuntimeError("failed to remove")
        ):
            result = await self.options.async_configure(flow_id, {"confirm": True})
        self.assertEqual((result["type"], result["reason"]), (FlowResultType.ABORT, "adoption_failed"))
        await self.hass.async_block_till_done()
        self.assertEqual(self.helper_entry.state, ConfigEntryState.LOADED)
        self.assertEqual(self.cello.state, ConfigEntryState.LOADED)
        helper_light = self.registry.async_get(self.light.entity_id)
        self.assertEqual(helper_light.id, self.light.id)
        self.assertEqual(helper_light.config_entry_id, self.helper_entry.entry_id)
        restored = self.registry.async_get(self.native_id)
        self.assertEqual((restored.id, restored.unique_id), (native.id, native.unique_id))
        flow_id = await self.preview()
        result = await self.options.async_configure(flow_id, {"confirm": True})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        self.assertFalse([url for _, url in self.calls if url.query])
