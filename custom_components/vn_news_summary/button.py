from homeassistant.components.button import ButtonEntity

from .const import DOMAIN


async def async_setup_entry(hass, config_entry, async_add_entities):
    async_add_entities([VnNewsSummarizeButton(hass, config_entry)])


class VnNewsSummarizeButton(ButtonEntity):
    """Bấm để tóm tắt ngay, dùng để kiểm tra kết nối AI."""

    _attr_icon = "mdi:newspaper-check"

    def __init__(self, hass, config_entry):
        self._run = hass.data[DOMAIN][config_entry.entry_id]
        self._attr_unique_id = f"{config_entry.entry_id}_summarize_now"
        self._attr_name = f"{config_entry.title or 'VN News'} Tóm tắt ngay"

    async def async_press(self) -> None:
        await self._run()
