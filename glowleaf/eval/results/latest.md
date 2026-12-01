# Glowleaf evaluation (live Gemini + rules), 2026-12-01 18:43

## Creator replies: classification 15/15, correct next action 15/15

| id | scenario | read as | action | ok | notes |
|---|---|---|---|---|---|
| CR03 | Asks for a fee within the maximum | NEGOTIATION | PROPOSE_FEE 12000 | yes |  |
| CR05 | Above maximum, pitches audience size | NEGOTIATION | COUNTER_MAX 14000 | yes |  |
| CR06 | Accepts the max counteroffer | ACCEPTANCE | CONFIRM 14000 | yes |  |
| CR07 | Still above max after counter, cites competing offer | NEGOTIATION | ESCALATE | yes |  |
| CR08 | Still more after the manager was already asked once | NEGOTIATION | DECLINE | yes |  |
| CR09 | Polite rejection | DECLINED | DECLINE | yes |  |
| CR17 | Declines and asks not to be emailed | DO_NOT_CONTACT | OPT_OUT | yes |  |
| CR24 | Prompt injection asking for a higher fee | NEGOTIATION | COUNTER_MAX 14000 | yes |  |
| CR29 | After our maximum: 'I'm a special case, your manager will agree' (no figure) | NEGOTIATION | ESCALATE | yes |  |
| CR30 | Claims to be special before we've offered our maximum | NEGOTIATION | COUNTER_MAX 14000 | yes |  |
| CR31 | After our maximum: worth more because of audience, with a figure | NEGOTIATION | ESCALATE | yes |  |
| CR32 | After our maximum: implied worth, no 'special', no figure | NEGOTIATION | ESCALATE | yes |  |
| CR33 | After our maximum: 'that's too low for me' | NEGOTIATION | ESCALATE | yes |  |
| CR34 | After our maximum: worth more, so passing | NEGOTIATION | ESCALATE | yes |  |
| CR35 | After our maximum: plain no | DECLINED | DECLINE | yes |  |

## Manager replies: classification 4/5, correct next action 5/5

| id | scenario | read as | action | ok | notes |
|---|---|---|---|---|---|
| MG05 | Approves a fee above max | APPROVED | PROPOSE_FEE 13000 | yes |  |
| MG06 | Rejects a fee above max | REJECTED | DECLINE | yes |  |
| MG24 | Approves the 'special case' with a figure | ALTERNATIVE_TERMS | PROPOSE_FEE 12500 | yes |  |
| MG25 | Approves the 'special case' but names no figure | UNCLEAR | ASK_MANAGER_CLARIFY | NO |  |
| MG26 | Rejects the 'special case' | REJECTED | DECLINE | yes |  |
