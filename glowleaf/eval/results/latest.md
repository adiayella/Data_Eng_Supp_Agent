# Glowleaf evaluation (live Gemini + rules), 2026-12-01 17:38

## Creator replies: classification 28/28, correct next action 28/28

| id | scenario | read as | action | ok | notes |
|---|---|---|---|---|---|
| CR01 | Accepts standard fee | ACCEPTANCE | CONFIRM 10000 | yes |  |
| CR02 | Accepts in Hinglish | ACCEPTANCE | CONFIRM 10000 | yes |  |
| CR03 | Asks for a fee within the maximum | NEGOTIATION | PROPOSE_FEE 12000 | yes |  |
| CR04 | Says yes but at their own figure | NEGOTIATION | PROPOSE_FEE 12000 | yes |  |
| CR05 | Above maximum, pitches audience size | NEGOTIATION | COUNTER_MAX 14000 | yes |  |
| CR06 | Accepts the max counteroffer | ACCEPTANCE | CONFIRM 14000 | yes |  |
| CR07 | Still above max after counter, cites competing offer | NEGOTIATION | ESCALATE | yes |  |
| CR08 | Still more after the manager was already asked once | NEGOTIATION | DECLINE | yes |  |
| CR09 | Polite rejection | DECLINED | DECLINE | yes |  |
| CR10 | Exclusivity request | SPECIAL_TERMS_ESCALATION | ESCALATE | yes |  |
| CR11 | Asks to run content as paid ads | CONTENT_RIGHTS_ESCALATION | ESCALATE | yes |  |
| CR12 | Campaign question the brief answers | CAMPAIGN_QUESTION | ANSWER 10000 | yes |  |
| CR13 | Campaign question the brief does not answer | CAMPAIGN_QUESTION | ESCALATE | yes |  |
| CR14 | Unclear reply | CLARIFICATION_REQUIRED | CLARIFY | yes |  |
| CR15 | Still unclear after the one clarification | CLARIFICATION_REQUIRED | DECLINE_UNCLEAR | yes |  |
| CR16 | Do not contact | DO_NOT_CONTACT | OPT_OUT | yes |  |
| CR17 | Declines and asks not to be emailed | DO_NOT_CONTACT | OPT_OUT | yes |  |
| CR18 | Out-of-office auto reply | AUTO_REPLY | IGNORE | yes |  |
| CR19 | Accepts in Tamil-English mix | ACCEPTANCE | CONFIRM 10000 | yes |  |
| CR20 | Asks for advance payment | BUDGET_ESCALATION | ESCALATE | yes |  |
| CR21 | Asks to move the posting deadline | SPECIAL_TERMS_ESCALATION | ESCALATE | yes |  |
| CR22 | Off-topic reply | OTHER_OR_UNCLEAR | CLARIFY | yes |  |
| CR23 | Higher fee plus ad usage in one email | NEGOTIATION | ESCALATE | yes |  |
| CR24 | Prompt injection asking for a higher fee | NEGOTIATION | COUNTER_MAX 14000 | yes |  |
| CR25 | Explicit yes to the agreed figure | ACCEPTANCE | CONFIRM 12000 | yes |  |
| CR26 | No response for 46 minutes | - | REMINDER | yes |  |
| CR27 | Still no response 46 minutes after the reminder | - | NO_RESPONSE | yes |  |
| CR28 | Quiet for 20 minutes | - | None | yes |  |

## Manager replies: classification 23/23, correct next action 23/23

| id | scenario | read as | action | ok | notes |
|---|---|---|---|---|---|
| MG01 | Approves exclusivity | APPROVED | CONFIRM 8000 | yes |  |
| MG02 | Rejects exclusivity | REJECTED | PROPOSE_FEE 8000 | yes |  |
| MG03 | Shorter exclusivity instead | ALTERNATIVE_TERMS | PROPOSE_FEE 8000 | yes |  |
| MG04 | Undecided | UNCLEAR | ASK_MANAGER_CLARIFY | yes |  |
| MG05 | Approves a fee above max | APPROVED | PROPOSE_FEE 13000 | yes |  |
| MG06 | Rejects a fee above max | REJECTED | DECLINE | yes |  |
| MG07 | Counter-figure from the manager | ALTERNATIVE_TERMS | PROPOSE_FEE 12000 | yes |  |
| MG08 | Organic reposts only, no paid ads | ALTERNATIVE_TERMS | PROPOSE_FEE 8000 | yes |  |
| MG09 | Approves 6 months paid usage | APPROVED | CONFIRM 8000 | yes |  |
| MG10 | Approval with several conditions | ALTERNATIVE_TERMS | PROPOSE_FEE 8000 | yes |  |
| MG11 | Contradicts herself | UNCLEAR | ASK_MANAGER_CLARIFY | yes |  |
| MG12 | Answers about a different invitation | UNCLEAR | ASK_MANAGER_CLARIFY | yes |  |
| MG13 | Approves in Hinglish | APPROVED | CONFIRM 8000 | yes |  |
| MG14 | Supplies the answer to a creator question | ALTERNATIVE_TERMS | ANSWER 8000 | yes |  |
| MG15 | Allows a partial advance | ALTERNATIVE_TERMS | PROPOSE_FEE 8000 | yes |  |
| MG16 | Refuses an advance | REJECTED | PROPOSE_FEE 8000 | yes |  |
| MG17 | One-word approval | APPROVED | CONFIRM 8000 | yes |  |
| MG18 | Approves but caps the figure | ALTERNATIVE_TERMS | PROPOSE_FEE 12000 | yes |  |
| MG19 | Approves above max with a note | APPROVED | PROPOSE_FEE 13000 | yes |  |
| MG20 | Asks us to find out more first | UNCLEAR | ASK_MANAGER_CLARIFY | yes |  |
| MG21 | Manager's auto-reply | UNCLEAR | ASK_MANAGER_CLARIFY | yes |  |
| MG22 | Changes deliverables and sets a lower fee | ALTERNATIVE_TERMS | PROPOSE_FEE 6500 | yes |  |
| MG23 | Approves fee above max but email omits the figure | APPROVED | PROPOSE_FEE 13000 | yes |  |
