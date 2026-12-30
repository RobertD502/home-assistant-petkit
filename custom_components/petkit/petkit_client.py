"""Extended PetKit API client adding YumShare Dual-Hopper (D4SH) support.

Only the endpoints/behaviour that differ for ``d4sh`` are implemented here.
Everything else is delegated to :class:`petkitaio.PetKitClient` so the
integration keeps following upstream fixes for other device types.
"""
from __future__ import annotations

from datetime import datetime
import logging
from typing import Any

from petkitaio import PetKitClient
from petkitaio.constants import Endpoint
from petkitaio.exceptions import PetKitError
from petkitaio.model import Feeder

LOGGER = logging.getLogger(__name__)

D4SH_TYPE = "d4sh"
DUAL_HOPPER_FEEDER_TYPES = {"d4s", D4SH_TYPE}
SOUND_LIST_FEEDER_TYPES = {"d3", D4SH_TYPE}

# Endpoints not yet present in petkitaio.
ENDPOINT_DEVICE_STATE = "devicestate"
ENDPOINT_REFRESH_HOME = "refreshHomeV2"
ENDPOINT_FEED_PLAN = "feed"


class ExtendedPetKitClient(PetKitClient):
    """PetKitClient subclass with YumShare Dual-Hopper (d4sh) support."""

    @staticmethod
    def _d4sh_endpoint(base_url: str, endpoint: str) -> str:
        """Return the D4SH API URL for an endpoint."""

        return f"{base_url}{D4SH_TYPE}/{endpoint}"

    async def _d4sh_request(
        self, endpoint: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        """POST to a D4SH endpoint with a freshly created header."""

        header = await self.create_header()
        url = self._d4sh_endpoint(self.base_url, endpoint)
        LOGGER.debug("D4SH request to %s", url)
        return await self._post(url, header, data)

    async def _d4sh_query_request(
        self, endpoint: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        """POST to a D4SH endpoint passing its arguments as query params.

        Endpoints such as ``getDeviceRecord``/``devicestate`` take their
        parameters in the query string rather than a form body.
        """

        header = await self.create_header()
        url = self._d4sh_endpoint(self.base_url, endpoint)
        LOGGER.debug("D4SH query request to %s", url)
        async with self._session.post(
            url, headers=header, params=params, timeout=self.timeout
        ) as resp:
            payload = await self._response(resp)
        return payload.get("result") or payload if isinstance(payload, dict) else payload

    async def _handle_feeder(self, device: dict[str, Any], header: dict[str, str]):
        """Handle parsing feeder data, adding the D4SH sound list.

        ``d4sh`` is not part of ``petkitaio``'s ``FEEDER_LIST`` so the shared
        helper cannot be reused for it. Other device types are delegated to
        upstream unchanged.
        """

        if str(device.get("type", "")).lower() != D4SH_TYPE:
            return await super()._handle_feeder(device, header)

        device_id = device["id"]
        detail = await self._post(
            f"{self.base_url}{D4SH_TYPE}/{Endpoint.DEVICE_DETAIL}",
            header,
            {"id": device_id},
        )
        result = detail["result"]
        feeder_id = result["id"]
        last_manual_feed_id = self.last_manual_feed_id.get(feeder_id)

        sound_list: dict[int, str] = {}
        if D4SH_TYPE in SOUND_LIST_FEEDER_TYPES:
            sound_list[-1] = "Default"
            sound_url = f"{self.base_url}{D4SH_TYPE}/{Endpoint.SOUND_LIST}"
            try:
                sound_response = await self._post(
                    sound_url, header, {"deviceId": device_id}
                )
                for sound in sound_response.get("result") or []:
                    sound_list[sound["id"]] = sound["name"]
            except PetKitError as err:
                LOGGER.warning(
                    "Failed to fetch sound list for d4sh (%s): %s", feeder_id, err
                )

        feeder_instance = Feeder(
            id=feeder_id,
            data=result,
            type=D4SH_TYPE,
            sound_list=sound_list,
            last_manual_feed_id=last_manual_feed_id,
        )
        return feeder_instance, feeder_id

    async def get_petkit_data(self):
        """Fetch all PetKit data, including D4SH devices.

        The upstream implementation only recognises ``petkitaio``'s known
        device types, so D4SH devices would be silently skipped. The roster
        loop is re-implemented minimally and every known type is delegated to
        the upstream ``_handle_*`` helpers.
        """

        from petkitaio.constants import (
            FEEDER_LIST,
            LITTER_LIST,
            PURIFIER_LIST,
            WATER_FOUNTAIN_LIST,
        )
        from petkitaio.model import PetKitData

        device_rosters = await self.get_device_rosters()
        fountains_data: dict[int, Any] = {}
        feeders_data: dict[int, Any] = {}
        litter_boxes_data: dict[int, Any] = {}
        purifiers_data: dict[int, Any] = {}
        header = await self.create_header()

        feeder_types = {feeder.lower() for feeder in FEEDER_LIST} | {D4SH_TYPE}
        fountain_types = {wf.lower() for wf in WATER_FOUNTAIN_LIST}
        litter_types = {lb.lower() for lb in LITTER_LIST}
        purifier_types = {pur.lower() for pur in PURIFIER_LIST}

        for group_id, device_roster in device_rosters.items():
            group_has_relay: bool = device_roster.get("result", {}).get(
                "hasRelay", False
            )
            devices = device_roster.get("result", {}).get("devices")
            if not devices:
                continue
            for device in devices:
                device_type = str(device.get("type", "")).lower()
                if device_type in fountain_types:
                    wf_instance, wf_id = await self._handle_water_fountain(
                        device=device, has_relay=group_has_relay, header=header
                    )
                    fountains_data[wf_id] = wf_instance
                elif device_type in feeder_types:
                    feeder_instance, feeder_id = await self._handle_feeder(
                        device=device, header=header
                    )
                    feeders_data[feeder_id] = feeder_instance
                elif device_type in litter_types:
                    lb_instance, lb_id = await self._handle_litter_box(
                        device=device, header=header
                    )
                    litter_boxes_data[lb_id] = lb_instance
                elif device_type in purifier_types:
                    purifier_instance, purifier_id = await self._handle_purifier(
                        device=device, header=header
                    )
                    purifiers_data[purifier_id] = purifier_instance

        pets_data = await self._handle_pets(header=header)
        return PetKitData(
            user_id=self.user_id,
            feeders=feeders_data,
            litter_boxes=litter_boxes_data,
            water_fountains=fountains_data,
            pets=pets_data,
            purifiers=purifiers_data,
        )

    async def cancel_manual_feed(self, feeder: Feeder) -> None:
        """Cancel a manual feed for D4S/D4SH; delegate otherwise."""

        if feeder.type not in DUAL_HOPPER_FEEDER_TYPES:
            return await super().cancel_manual_feed(feeder)
        if feeder.last_manual_feed_id is None:
            raise PetKitError(
                "Unable to cancel manual feeding. No valid last manual feeding ID found."
            )

        data = {
            "day": str(datetime.now().date()).replace("-", ""),
            "deviceId": feeder.id,
            "id": feeder.last_manual_feed_id,
        }
        header = await self.create_header()
        self.last_manual_feed_id[feeder.id] = None
        feeder.last_manual_feed_id = None
        await self._post(
            f"{self.base_url}{feeder.type}/{Endpoint.CANCEL_FEED}", header, data
        )

    async def food_replenished(self, feeder: Feeder) -> None:
        """Tell PetKit servers a dual-hopper feeder was replenished."""

        if feeder.type not in DUAL_HOPPER_FEEDER_TYPES:
            return await super().food_replenished(feeder)
        header = await self.create_header()
        await self._post(
            f"{self.base_url}{feeder.type}/{Endpoint.REPLENISHED_FOOD}",
            header,
            {"deviceId": feeder.id, "noRemind": 3},
        )

    async def get_d4sh_device_record(self, device_id: int, day: str) -> dict[str, Any]:
        """Fetch the D4SH daily record (pet-identified activity)."""

        return await self._d4sh_query_request(
            "getDeviceRecord", {"deviceId": device_id, "days": day}
        )

    async def get_d4sh_state(self, device_id: int) -> dict[str, Any]:
        """Fetch the D4SH device state."""

        return await self._d4sh_query_request(ENDPOINT_DEVICE_STATE, {"id": device_id})

    async def get_d4sh_home(self, device_id: int, day: str) -> dict[str, Any]:
        """Fetch the D4SH home snapshot."""

        return await self._d4sh_query_request(
            ENDPOINT_REFRESH_HOME, {"deviceId": device_id, "day": day}
        )

    async def get_d4sh_feed_plan(self, device_id: int) -> dict[str, Any]:
        """Fetch the D4SH feeding plan."""

        return await self._d4sh_query_request(ENDPOINT_FEED_PLAN, {"deviceId": device_id})
