# CloseAndKeep API cheat sheet

Base: `https://api.closeandkeep.com`  
Auth: `Authorization: Bearer cak_…`

| Method | Path | Notes |
|--------|------|-------|
| GET | `/gifts` | Public. Pack ids + live prices. |
| GET | `/prospects` | List owned prospects; reuse by email before create. |
| POST | `/prospects` | `{ name, email, deal_status: open\|won\|lost }` |
| POST | `/gift-orders` | See skill body; creates a draft and returns `review_url`. |
| GET | `/gift-orders` | List owned orders. |
| GET | `/gift-orders/{id}` | Status / payment_status. |

Gift id: `cookies-4`. Note max 150 characters.
