"""Language selection for isolated Chinese and English platform instances."""

import os
from typing import Literal

EN = os.environ.get("VIOT_LANG") == "en"


def t(zh: str, en: str) -> str:
    return en if EN else zh


AlertLevel = Literal["Warning", "Critical"] if EN else Literal["一般", "严重"]
AlertResult = (
    Literal["Confirmed", "False alarm", "Dismissed", "Resolved"]
    if EN
    else Literal["属实", "误报", "忽略", "已解决"]
)
