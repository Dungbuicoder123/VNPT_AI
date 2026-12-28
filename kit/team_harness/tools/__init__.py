"""Role 2 & Role 3 container tools package."""
from __future__ import annotations

from ..interfaces import BaseTool, DefaultShellTool
from .common import extract_image_envelope
from .data import InspectExcelTool, VietnameseEncodingTool
from .gui import DesktopGUITool
from .media import InspectImageTool, ReadPDFTool
from .schedule import ScheduleTool
from .validator import ValidateOutputTool
from .web import WebRequestTool, has_web_write_intent


def default_tools(
    *,
    max_output_chars: int = 16_000,
    read_only_web: bool = False,
) -> list[BaseTool]:
    """Build the default tool suite automatically loaded by TeamAgent."""
    return [
        DefaultShellTool(max_output_chars=max_output_chars),
        WebRequestTool(read_only=read_only_web, max_output_chars=max_output_chars),
        ReadPDFTool(max_output_chars=max_output_chars),
        InspectImageTool(),
        InspectExcelTool(max_output_chars=max_output_chars),
        VietnameseEncodingTool(max_output_chars=max_output_chars),
        ValidateOutputTool(max_output_chars=max_output_chars),
        DesktopGUITool(),
        ScheduleTool(),
    ]


__all__ = [
    "DesktopGUITool",
    "InspectExcelTool",
    "InspectImageTool",
    "ReadPDFTool",
    "ValidateOutputTool",
    "VietnameseEncodingTool",
    "WebRequestTool",
    "default_tools",
    "extract_image_envelope",
    "has_web_write_intent",
]
