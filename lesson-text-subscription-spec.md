# Lesson text with consumer subscriptions

## Summary

The goal is to use an existing consumer subscription for lesson text through a provider's official account sign-in. As of December 31, 2026, we have not verified any additional route that meets the requirements below. This spec records what stays available and what would qualify for a future change. It does not authorize a new provider connection.

## Product behavior

1. Keep the current ChatGPT plan connection and all existing API-key options. Do not change provider defaults, saved selections, or billing behavior.
2. Keep Direct Grok available through its existing developer-key route. Treat it as separately billed unless xAI confirms allowance for this endpoint. Do not add a Grok subscription connection or imply that the developer key uses a consumer allowance.
3. Do not add a Gemini, Antigravity, or Claude subscription connection unless the provider supports this app's lesson-text use through direct consumer-plan sign-in. Subscription-linked API credits are not a substitute.
4. Do not add a MiniMax connection, direct or through Ollama, unless official MiniMax account sign-in is available for this use. Leave the existing MiniMax billing options unchanged.
5. Limit any future subscription connection to lesson text. Keep narration, illustrations, video, transcription, and app sign-in unchanged. Do not fall back to another account, key, provider, or billing source.

## Decisions and evidence

| Route | Decision and reason |
| --- | --- |
| Gemini / Antigravity | The [Gemini API credit benefit](https://aistudio.google.com/docs/google-ai-plans) applies to eligible API-key usage, not Antigravity quota. The [direct-use pilot](https://aistudio.google.com/docs/google-ai-plan-in-other-apps) does not list Learning Tutor. [Antigravity ACP](https://antigravity.google/docs/ide/extensions/acp/) documents a third-party agent client interface; it does not establish support for standalone tutoring inference under the plan. Keep the existing Gemini API-key option. |
| Claude | Eligible subscribers can claim [Claude API credits](https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers) for a Console key. That is not account sign-in for this app. [Claude Code terms](https://code.claude.com/docs/en/legal-and-compliance) distinguish signing into the official binary from third-party use of plan credentials. Keep the existing Claude API-key option. |
| Grok | [Grok plans](https://grok.com/pricing) advertise API access. [Developer billing](https://docs.grok.com/console/billing) documents separate credits or invoicing. The reviewed sources do not confirm that the existing chat-completions endpoint draws from the consumer allowance. Keep Direct Grok as the developer-key route. |
| MiniMax | The existing [MiniMax M Plan](https://platform.minimax.io/docs/m-plan/faq) uses a key. [Ollama Cloud](https://docs.ollama.com/cloud) can serve MiniMax models using Ollama credentials, not a MiniMax account. Neither meets the requester's stated condition. |

The requester required direct consumer-plan sign-in, accepted keeping separately billed Direct Grok, and excluded new MiniMax work unless official account sign-in becomes available. Substituting API credits could support some subscribers today, but would not give them the requested sign-in flow. Reusing credentials from a first-party client or an undocumented endpoint does not qualify.

Google app sign-in and Gemini media ([#5](https://github.com/lraymaddox/learning-tutor/issues/5)) and Ollama Cloud text ([#9](https://github.com/lraymaddox/learning-tutor/issues/9)) remain separate work. Neither is a prerequisite or an implied change.

## Validation criteria

- Verify that this revision's PR diff contains only this spec. No application or provider behavior should change.
- Before proposing a connector, link official documentation or written provider confirmation for both the sign-in flow and entitlement. The sources must cover this type of third-party lesson-text app, the inference endpoint, supported plans, and what usage is charged. A general API-access entitlement is not enough.
- For an eligible connector, run a smoke test with a consenting, eligible test account and nonsensitive lesson input. Verify successful text generation and confirm the usage source in the provider's dashboard or equivalent evidence. Test failure without developer-key fallback, and test disconnect. Do not use fixture results as evidence of live billing. Keep the connector unreleased until these checks pass.
