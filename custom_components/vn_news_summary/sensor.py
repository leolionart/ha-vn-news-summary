import asyncio
import copy
import logging
import re
import time
from datetime import timedelta

from homeassistant.components import persistent_notification
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    CoordinatorEntity,
)
from homeassistant.components.sensor import SensorEntity
from homeassistant.util import dt as dt_util

from .bulletin import (
    build_bulletin, build_podcast, STATUS_OK, STATUS_NO_NEW, STATUS_ERROR, STATUS_QUIET,
)
from .const import (
    DOMAIN, CONF_API_KEY, CONF_AI_PROVIDER, CONF_SOURCES,
    CONF_UPDATE_INTERVAL, CONF_PROMPT, CONF_MODEL, CONF_SUMMARY_LENGTH, CONF_BASE_URL,
    CONF_MAX_ARTICLES, CONF_INCLUDE_KEYWORDS, CONF_EXCLUDE_KEYWORDS,
    CONF_QUIET_START, CONF_QUIET_END, CONF_AI_TIMEOUT, CONF_AI_RETRY, CONF_FALLBACK_MODEL,
    DEFAULT_MODEL, DEFAULT_LENGTH,
    DEFAULT_MAX_ARTICLES, DEFAULT_INCLUDE_KEYWORDS, DEFAULT_EXCLUDE_KEYWORDS,
    DEFAULT_QUIET_START, DEFAULT_QUIET_END, DEFAULT_AI_TIMEOUT, DEFAULT_AI_RETRY, DEFAULT_FALLBACK_MODEL,
    CONF_NOTIFY_SERVICE, DEFAULT_NOTIFY_SERVICE
)

_LOGGER = logging.getLogger(__name__)

def _uses_fixed_ids(hass, config_entry) -> bool:
    """Chọn kiểu đặt ID mà không đổi entity đã đăng ký.

    Entry chính dùng ID cố định (sensor.vn_news_*); entry thêm sau, hoặc bản cài
    đã đăng ký ID theo entry_id, tiếp tục dùng ID theo entry_id.
    """
    registry = er.async_get(hass)
    if registry.async_get_entity_id("sensor", DOMAIN, f"{config_entry.entry_id}_podcast"):
        return False
    fixed = registry.async_get_entity_id("sensor", DOMAIN, "vn_news_podcast_master")
    if fixed:
        return registry.async_get(fixed).config_entry_id == config_entry.entry_id
    return hass.config_entries.async_entries(DOMAIN)[0].entry_id == config_entry.entry_id

def _identity(entry_id, entry_title, fixed_ids, key, label):
    """Trả về (unique_id, entity_id, tên) cho một sensor."""
    if fixed_ids:
        unique_id = {"podcast": "vn_news_podcast_master", "status": "vn_news_status"}.get(
            key, f"vn_news_article_{key}")
        slug, title = "vn_news", "VN News"
    else:
        unique_id = f"{entry_id}_{key}" if key in ("podcast", "status") else f"{entry_id}_article_{key}"
        slug, title = entry_title.lower().replace(" ", "_")[:20], entry_title
    if key in ("podcast", "status"):
        entity_id = f"sensor.{slug}_{key}"
    else:
        entity_id = f"sensor.{slug}_{key:02d}" if fixed_ids else f"sensor.{slug}_news_{key:02d}"
        label = f"News {key}" if not fixed_ids else str(key)
    return unique_id, entity_id, f"{title} {label}"

async def async_setup_entry(hass, config_entry, async_add_entities):
    config = config_entry.data.copy()
    if config_entry.options:
        config.update(config_entry.options)

    api_key = config.get(CONF_API_KEY)
    provider = config.get(CONF_AI_PROVIDER, "gemini")
    model_name = config.get(CONF_MODEL, DEFAULT_MODEL)
    summary_len = config.get(CONF_SUMMARY_LENGTH, DEFAULT_LENGTH)
    user_style = config.get(CONF_PROMPT, "")
    base_url = config.get(CONF_BASE_URL, "")

    raw_sources = config.get(CONF_SOURCES, "")
    sources = []
    if raw_sources:
        # Hỗ trợ bật/tắt nguồn bằng # ở đầu dòng
        for s in re.split(r'[\n,]+', raw_sources):
            s = s.strip()
            if s and not s.startswith('#') and len(s) > 10:
                sources.append(s)

    interval = config.get(CONF_UPDATE_INTERVAL, 60)

    # Advanced settings
    max_articles = config.get(CONF_MAX_ARTICLES, DEFAULT_MAX_ARTICLES)
    include_keywords = config.get(CONF_INCLUDE_KEYWORDS, DEFAULT_INCLUDE_KEYWORDS)
    exclude_keywords = config.get(CONF_EXCLUDE_KEYWORDS, DEFAULT_EXCLUDE_KEYWORDS)
    quiet_start = config.get(CONF_QUIET_START, DEFAULT_QUIET_START)
    quiet_end = config.get(CONF_QUIET_END, DEFAULT_QUIET_END)
    ai_timeout = config.get(CONF_AI_TIMEOUT, DEFAULT_AI_TIMEOUT)
    ai_retry = config.get(CONF_AI_RETRY, DEFAULT_AI_RETRY)
    fallback_model = config.get(CONF_FALLBACK_MODEL, DEFAULT_FALLBACK_MODEL)

    notify_service = (config.get(CONF_NOTIFY_SERVICE, DEFAULT_NOTIFY_SERVICE) or "").strip()
    settings = {
        "api_key": api_key,
        "provider": provider,
        "sources": sources,
        "prompt": user_style,
        "model": model_name,
        "summary_length": summary_len,
        "base_url": base_url,
        "max_articles": max_articles,
        "include_keywords": include_keywords,
        "exclude_keywords": exclude_keywords,
        "quiet_start": quiet_start,
        "quiet_end": quiet_end,
        "ai_timeout": ai_timeout,
        "ai_retry": ai_retry,
        "fallback_model": fallback_model,
    }

    # Lưu bản tin và các tin đã hiển thị để không mất khi khởi động lại
    store = Store(hass, 1, f"{DOMAIN}.{config_entry.entry_id}")
    state = await store.async_load() or {}
    lock = asyncio.Lock()
    notification_id = f"{DOMAIN}_{config_entry.entry_id}"

    async def async_report(result):
        """Báo lỗi lên HASS và điện thoại; tự gỡ thông báo khi đã chạy lại được."""
        if result["status"] in (STATUS_OK, STATUS_NO_NEW):
            persistent_notification.async_dismiss(hass, notification_id)
            return
        if result["status"] != STATUS_ERROR:
            return

        title = "Tóm tắt tin tức bị lỗi"
        message = result["error"]
        persistent_notification.async_create(hass, message, title=title, notification_id=notification_id)

        # Chỉ đẩy lên điện thoại tối đa 1 lần mỗi ngày
        today = dt_util.now().date().isoformat()
        if not notify_service or state.get("notified_date") == today:
            return
        domain, _, service = notify_service.rpartition(".")
        try:
            await hass.services.async_call(
                domain or "notify", service,
                {"title": title, "message": message[:500]}, blocking=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Không gửi được thông báo qua %s: %s", notify_service, err)
            return
        state["notified_date"] = today
        await store.async_save(state)

    async def async_update_data(force=False):
        async with lock:
            now = dt_util.now()
            try:
                new_state, result = await hass.async_add_executor_job(
                    build_bulletin, copy.deepcopy(state), settings, now, force
                )
            except Exception as err:  # noqa: BLE001 - lỗi ngoài dự kiến cũng phải báo
                _LOGGER.exception("Lỗi không mong đợi khi tạo bản tin")
                result = {
                    "status": STATUS_ERROR, "items": [], "warnings": [],
                    "error": f"Lỗi không mong đợi: {type(err).__name__}: {err}",
                    "last_success": state.get("last_success"),
                    "last_attempt": now.isoformat(timespec="seconds"),
                }
            else:
                state.clear()
                state.update(new_state)
                await store.async_save(state)
            if result["error"]:
                _LOGGER.error(result["error"])
            # Chạy tay thì đã có thông báo riêng, không đẩy lên điện thoại
            if not force:
                await async_report(result)
            return result

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name="vn_news_sensor",
        update_method=async_update_data,
        update_interval=timedelta(minutes=interval),
    )

    async def async_summarize_now():
        """Tóm tắt ngay theo yêu cầu và báo AI có hoạt động hay không."""
        manual_id = f"{notification_id}_manual"
        persistent_notification.async_create(
            hass, "Đang tải tin và gọi AI, vui lòng chờ…",
            title="Tóm tắt tin ngay", notification_id=manual_id)
        started = time.monotonic()
        result = await async_update_data(force=True)
        seconds = round(time.monotonic() - started, 1)
        coordinator.async_set_updated_data(result)

        if result["status"] == STATUS_ERROR:
            title, message = "Tóm tắt tin: LỖI", result["error"]
        elif result["status"] == STATUS_NO_NEW:
            title = "Tóm tắt tin: chưa gọi AI"
            message = "Nguồn tin không có bài nào trong 48 giờ qua phù hợp bộ lọc."
        else:
            persistent_notification.async_dismiss(hass, notification_id)
            title = "Tóm tắt tin: AI hoạt động"
            message = (f"Model {result['model']} đã tóm tắt {len(result['items'])} tin "
                       f"trong {seconds} giây.")
            if result["ai_failures"]:
                message += "\n\nModel chính bị lỗi: " + " | ".join(result["ai_failures"])
        persistent_notification.async_create(
            hass, message, title=title, notification_id=manual_id)
        return {
            "status": result["status"],
            "model": result.get("model"),
            "news_count": len(result["items"]),
            "seconds": seconds,
            "error": result["error"],
            "ai_failures": result.get("ai_failures", []),
        }

    hass.data[DOMAIN][config_entry.entry_id] = async_summarize_now

    # Hiện lại bản tin hôm nay (nếu có) ngay sau khi khởi động
    if state.get("date") == dt_util.now().date().isoformat() and state.get("items"):
        coordinator.data = {
            "status": STATUS_OK, "items": state["items"], "error": None, "warnings": [],
            "last_success": state.get("last_success"), "last_attempt": None,
        }

    hass.async_create_background_task(coordinator.async_refresh(), "vn_news_summary_initial_refresh")

    # Cập nhật ngay khi hết giờ im lặng, không chờ đến chu kỳ kế tiếp
    try:
        end_hour, end_minute = (int(x) for x in quiet_end.split(":"))
    except ValueError:
        _LOGGER.warning("Giờ kết thúc im lặng không hợp lệ: %s", quiet_end)
    else:
        async def async_refresh_after_quiet(_now):
            await coordinator.async_refresh()

        config_entry.async_on_unload(async_track_time_change(
            hass, async_refresh_after_quiet, hour=end_hour, minute=end_minute, second=5
        ))

    entry_id = config_entry.entry_id
    entry_title = config_entry.title or "VN News"
    fixed_ids = _uses_fixed_ids(hass, config_entry)

    def identity(key, label=""):
        return _identity(entry_id, entry_title, fixed_ids, key, label)

    # 20 sensor con (mỗi sensor 1 bài), 1 sensor Podcast và 1 sensor trạng thái
    sensors = [VnNewsChildSensor(coordinator, i, identity(i + 1)) for i in range(20)]
    sensors.append(VnNewsPodcastSensor(coordinator, identity("podcast", "Podcast Mode")))
    sensors.append(VnNewsStatusSensor(coordinator, identity("status", "Status")))
    async_add_entities(sensors, False)

def _items(coordinator):
    return (coordinator.data or {}).get("items", [])

class VnNewsChildSensor(CoordinatorEntity, SensorEntity):
    def __init__(self, coordinator, index, identity):
        super().__init__(coordinator)
        self._index = index
        self._attr_unique_id, self.entity_id, self._attr_name = identity
        self._attr_icon = "mdi:newspaper"

    @property
    def state(self):
        data = _items(self.coordinator)
        if len(data) > self._index:
            return data[self._index].get('summary', 'Lỗi')[:200] + "..."
        return "Trống"

    @property
    def extra_state_attributes(self):
        data = _items(self.coordinator)
        if len(data) > self._index:
            item = data[self._index]
            return {
                "full_summary": item.get('summary', ''),
                "title": item.get('title', ''),
                "link": item.get('link', ''), # Link gốc bài báo
            }
        return {"status": "No Data"}

    @property
    def entity_picture(self):
        """Hiển thị ảnh thumbnail bài báo"""
        data = _items(self.coordinator)
        if len(data) > self._index:
            return data[self._index].get('image', None)
        return None

class VnNewsPodcastSensor(CoordinatorEntity, SensorEntity):
    """Sensor đặc biệt chứa nội dung gộp để đọc 1 lần"""
    def __init__(self, coordinator, identity):
        super().__init__(coordinator)
        self._attr_unique_id, self.entity_id, self._attr_name = identity
        self._attr_icon = "mdi:podcast"

    @property
    def state(self):
        data = _items(self.coordinator)
        if data:
            return "Sẵn sàng phát"
        if (self.coordinator.data or {}).get("status") == STATUS_ERROR:
            return "Lỗi"
        return "Không có tin"

    @property
    def extra_state_attributes(self):
        data = _items(self.coordinator)
        if data:
            content, count = build_podcast(data)
            return {
                "podcast_content": content,
                "news_count": count,
                "total_available": len(data),
            }
        status = (self.coordinator.data or {}).get("status")
        if status == STATUS_ERROR:
            message = "Hôm nay chưa tạo được bản tin do lỗi. Bạn hãy xem thông báo trên Home Assistant."
        elif status in (STATUS_NO_NEW, STATUS_QUIET):
            message = "Hiện chưa có tin mới."
        else:
            message = "Chưa có dữ liệu tin tức."
        return {"podcast_content": message, "news_count": 0, "total_available": 0}

class VnNewsStatusSensor(CoordinatorEntity, SensorEntity):
    """Trạng thái lần cập nhật gần nhất: ok, no_new, quiet hoặc error."""
    def __init__(self, coordinator, identity):
        super().__init__(coordinator)
        self._attr_unique_id, self.entity_id, self._attr_name = identity

    @property
    def state(self):
        return (self.coordinator.data or {}).get("status")

    @property
    def icon(self):
        return "mdi:alert-circle" if self.state == STATUS_ERROR else "mdi:check-circle-outline"

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data or {}
        return {
            "error": data.get("error"),
            "warnings": data.get("warnings", []),
            "news_count": len(data.get("items", [])),
            "last_success": data.get("last_success"),
            "last_attempt": data.get("last_attempt"),
        }
