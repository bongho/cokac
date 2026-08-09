"""Discord file handler stub — attachment up/down is Phase 3 work.

Discord `Message.attachments` gives a list of `discord.Attachment` with
`.url` (CDN) and `.read()` (bytes). Plan:
  - on_message: iterate attachments, save under STATE_DIR/uploads/
  - /download <path>: send file back via `await channel.send(file=discord.File(path))`
"""
from __future__ import annotations
