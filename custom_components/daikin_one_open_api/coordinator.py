"""DataUpdateCoordinator for daikin_one_open_api."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    DaikinOneOpenApiClientAuthenticationError,
    DaikinOneOpenApiClientError,
    DaikinOneOpenApiClientRateLimitError,
)
from .api_types import (
    DaikinOneOpenApiThermostatStateResponse,
    ThermostatMode,
)
from .const import DOMAIN

if TYPE_CHECKING:
    import logging

    from homeassistant.core import HomeAssistant

    from .api_types import (
        FanCirculateSchedule,
        FanCirculateSpeed,
    )
    from .data import DaikinOneOpenApiConfigEntry

# Per https://www.daikinone.com/openapi/documentation/index.html
UPDATE_INTERVAL_MINUTES = 3

TEMPERATURE_SET_INCREMENT_CELCIUS = 0.1


# https://developers.home-assistant.io/docs/integration_fetching_data#coordinated-single-api-poll-for-data-for-all-entities
class DaikinOneOpenApiDataUpdateCoordinator(
    DataUpdateCoordinator[DaikinOneOpenApiThermostatStateResponse]
):
    """Class to manage fetching data from the API; only manages a single device."""

    config_entry: DaikinOneOpenApiConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        logger: logging.Logger,
        config_entry: DaikinOneOpenApiConfigEntry,
        device_id: str,
    ) -> None:
        """Construct a DaikinOneOpenApiDataUpdateCoordinator."""
        super().__init__(
            hass,
            logger,
            name=f"{DOMAIN}_{device_id}",
            update_interval=timedelta(minutes=UPDATE_INTERVAL_MINUTES),
            config_entry=config_entry,
        )

        self._device_id = device_id

    def _get_valid_setpoints(
        self,
        mode: ThermostatMode | None = None,
        heat_setpoint: float | None = None,
        cool_setpoint: float | None = None,
    ) -> tuple[float, float]:
        """
        Adjust setpoints based on the setpoint min, max, and delta.

        Returns [heat, cool].
        """
        setpoint_min = self.data.setpoint_minimum
        setpoint_max = self.data.setpoint_maximum
        setpoint_delta = self.data.setpoint_delta

        _heat_setpoint: float
        _cool_setpoint: float

        # Compute both setpoints from the mode.
        if mode in (ThermostatMode.AUTO, ThermostatMode.OFF):
            _heat_setpoint = (
                heat_setpoint if heat_setpoint is not None else self.data.heat_setpoint
            )
            _cool_setpoint = (
                cool_setpoint if cool_setpoint is not None else self.data.cool_setpoint
            )
        if mode in (ThermostatMode.HEAT, ThermostatMode.EMERGENCY_HEAT):
            _heat_setpoint = (
                heat_setpoint if heat_setpoint is not None else self.data.heat_setpoint
            )

            # Try to preserve cool setpoint, otherwise override it.
            _cool_setpoint = (
                self.data.cool_setpoint
                if self.data.cool_setpoint - _heat_setpoint >= setpoint_delta
                else _heat_setpoint + setpoint_delta
            )
        if mode == ThermostatMode.COOL:
            _cool_setpoint = (
                cool_setpoint if cool_setpoint is not None else self.data.cool_setpoint
            )

            # Try to preserve heat setpoint, otherwise override it.
            _heat_setpoint = (
                self.data.heat_setpoint
                if _cool_setpoint - self.data.heat_setpoint >= setpoint_delta
                else _cool_setpoint - setpoint_delta
            )

        # Clamp setpoints between min and max.
        _heat_setpoint = min(max(setpoint_min, _heat_setpoint), setpoint_max)
        _cool_setpoint = min(max(setpoint_min, _cool_setpoint), setpoint_max)

        # Handle swapped handles (this should never happen).
        if _heat_setpoint > _cool_setpoint:
            swap = _heat_setpoint
            _heat_setpoint = _cool_setpoint
            _cool_setpoint = swap

        # Esure we are within the setpoint delta.
        if _cool_setpoint - _heat_setpoint < setpoint_delta:
            center = _heat_setpoint + ((_cool_setpoint - _heat_setpoint) / 2)

            # Clamp center to ensure valid setpoints within the min and max.
            center = min(
                max(setpoint_min + setpoint_delta / 2, center),
                setpoint_max - setpoint_delta / 2,
            )

            _heat_setpoint = center - setpoint_delta / 2
            _cool_setpoint = center + setpoint_delta / 2

        # Clamp to the increment.
        _heat_setpoint = (
            round(_heat_setpoint / TEMPERATURE_SET_INCREMENT_CELCIUS)
            * TEMPERATURE_SET_INCREMENT_CELCIUS
        )
        _cool_setpoint = (
            round(_cool_setpoint / TEMPERATURE_SET_INCREMENT_CELCIUS)
            * TEMPERATURE_SET_INCREMENT_CELCIUS
        )

        return _heat_setpoint, _cool_setpoint

    async def set_device_mode_and_setpoints(
        self,
        *,
        mode: ThermostatMode | None = None,
        heat_setpoint: float | None = None,
        cool_setpoint: float | None = None,
    ) -> None:
        """
        Set device mode and setpoints.

        Setpoints are validated and fixed if invalid.
        """
        mode = self.data.mode if mode is None else mode

        heat_setpoint, cool_setpoint = self._get_valid_setpoints(
            mode, heat_setpoint, cool_setpoint
        )

        try:
            await self.config_entry.runtime_data.client.set_device_mode_and_setpoints(
                self._device_id,
                mode,
                heat_setpoint,
                cool_setpoint,
            )
        except DaikinOneOpenApiClientAuthenticationError as exception:
            raise ConfigEntryAuthFailed(exception) from exception
        except DaikinOneOpenApiClientError as exception:
            raise UpdateFailed(exception) from exception

        self.async_set_updated_data(
            self.data.model_copy(
                update={
                    "mode": mode,
                    "heat_setpoint": heat_setpoint,
                    "cool_setpoint": cool_setpoint,
                }
            )
        )

    async def set_device_schedule(
        self,
        *,
        schedule_enabled: bool | None = None,
    ) -> None:
        """Set device schedule state."""
        schedule_enabled = (
            self.data.schedule_enabled if schedule_enabled is None else schedule_enabled
        )

        try:
            await self.config_entry.runtime_data.client.set_device_schedule(
                self._device_id,
                schedule_enabled,
            )
        except DaikinOneOpenApiClientAuthenticationError as exception:
            raise ConfigEntryAuthFailed(exception) from exception
        except DaikinOneOpenApiClientError as exception:
            raise UpdateFailed(exception) from exception

        self.async_set_updated_data(
            self.data.model_copy(
                update={
                    "schedule_enabled": schedule_enabled,
                }
            )
        )

    async def set_device_fan_mode(
        self,
        *,
        fan_circulate: FanCirculateSchedule | None = None,
        fan_circulate_speed: FanCirculateSpeed | None = None,
    ) -> None:
        """Set device fan mode."""
        fan_circulate = (
            self.data.fan_circulate if fan_circulate is None else fan_circulate
        )
        fan_circulate_speed = (
            self.data.fan_circulate_speed
            if fan_circulate_speed is None
            else fan_circulate_speed
        )

        # This should not be enabled unless the above values are not None.
        assert fan_circulate is not None  # noqa: S101
        assert fan_circulate_speed is not None  # noqa: S101

        try:
            await self.config_entry.runtime_data.client.set_device_fan_mode(
                self._device_id,
                fan_circulate,
                fan_circulate_speed,
            )
        except DaikinOneOpenApiClientAuthenticationError as exception:
            raise ConfigEntryAuthFailed(exception) from exception
        except DaikinOneOpenApiClientError as exception:
            raise UpdateFailed(exception) from exception

        self.async_set_updated_data(
            self.data.model_copy(
                update={
                    "fan_circulate": fan_circulate,
                    "fan_circulate_speed": fan_circulate_speed,
                }
            )
        )

    async def _async_update_data(self) -> Any:
        """Update data via library."""
        try:
            return await self.config_entry.runtime_data.client.get_device_state(
                self._device_id
            )
        except DaikinOneOpenApiClientAuthenticationError as exception:
            raise ConfigEntryAuthFailed(exception) from exception
        except DaikinOneOpenApiClientRateLimitError as exception:
            raise UpdateFailed(
                exception,
                retry_after=exception.retry_after,
            ) from exception
        except DaikinOneOpenApiClientError as exception:
            raise UpdateFailed(exception) from exception
