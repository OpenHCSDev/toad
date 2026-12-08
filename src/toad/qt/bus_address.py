"""Remote bus address input control shared by the Welcome page and bus switcher."""

from __future__ import annotations

from PySide6.QtWidgets import QLineEdit
from toad.client.bus_selection import BusAddressEntry, BusPickerHost


class BusAddress(BusAddressEntry, QLineEdit):
    """Where a reader types a machine to add by hand, under the welcome's Buses
    (`BusAddressEntry`, the field Textual's picker inherits too)."""

    def __init__(self, host: BusPickerHost) -> None:
        super().__init__(placeholderText=self.address_placeholder)
        self.returnPressed.connect(lambda: self.submit_address(host))

    def typed_address(self) -> str:
        return self.text()

    def clear_address(self) -> None:
        self.clear()
