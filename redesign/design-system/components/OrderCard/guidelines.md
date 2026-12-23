A card per thing waiting on you, oldest first (was ItemRow).

- The left part (monogram, instruction, sub-line "account · class · reason") is a link that opens the item sheet.
- The button beside it is a real, separate 44px button (`control` / `on-control`, 12px radius) that does what it says: **Book** books the fill and shows a Toast with Undo; **Ticket** opens the Montrose ticket. Its aria-label names the order.
- The age ("12h") sits between them in `ink-muted`. Never nest the button inside the link.
