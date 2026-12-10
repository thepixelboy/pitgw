# RPC policy

The production adapter exposes four typed operations. Status reports only the
asserted user's session and active operation. Prompt accepts plain text and
an expected generation. Cancellation requires the active user's operation
and generation. New session atomically replaces the user's association with a
fresh provisional session after ownership is verified.

Only the adapter uses native `get_state`, `prompt` and `abort`. Other native
calls are unavailable, including session switching, direct shell execution,
steering, follow-up, and profile mutation. There is no raw RPC tunnel.
The v1 schema retains its reserved thinking-level capability for transport
compatibility. Production declines it in every mode.

The gateway recognizes exact built-in commands, optionally followed by
`@` and its own ASCII bot username matched case-insensitively. A fixed
Unicode whitespace table is used to locate the first content character.
Other leading ASCII slash input, empty or over-limit text and invalid
Unicode are rejected. The adapter repeats prompt validation and receives
accepted text unchanged. Input classification controls entry into the
conversation profile. An authorized extension can still transform input.

Tools and extensions are independent administrator-controlled Pi settings.
Granting a tool does not add a Telegram command or authorize native RPC
forwarding.
