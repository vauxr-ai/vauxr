# Fast Delegator

Fast Delegator is a bundled Pipeline agent plugin that answers quick voice
requests directly with a fast model and hands requests it cannot fulfill
reliably to a configured target agent in the background.

## Setup

1. In **Agents → + Add Agent**, choose **Fast Delegator** and create an
   instance.
2. In the instance's **Agent settings → Configuration** tab (which opens
   automatically after creation, or via the agent's action menu), configure:
   - **Model profile**: an Ollama or OpenAI-compatible profile for fast replies.
   - **Target agent**: a backing agent available to the device (must be a
     different agent from the Fast Delegator instance itself; can also be
     selected from the **Voice Pipeline** graph).
   - **System prompt** *(optional)*: overrides the default front-end prompt.
3. Select the Fast Delegator instance as the device's conversation agent.

Each Fast Delegator agent stores its own model profile, target agent, and
system prompt via the owner-only
[instance settings API](../site/api-http-settings.md#plugin-distribution-and-declared-settings).

### Optional capabilities

Fast Delegator can optionally invoke allowlisted **webhooks** and **client
actions** when explicitly requested by the user. Both are off by default and
require owner grants before the plugin can see or call them.

## Behavior

- **Direct replies:** Greetings, small talk, and questions the fast model can
  answer reliably are handled directly in one or two short sentences.
- **Background delegation:** Permitted requests that need current information,
  external access, personal context, or tools the fast model lacks are
  dispatched to the configured target agent in the background.
- **Speaker & device context:** When speaker identification or a device display
  name is available, Fast Delegator passes the identified speaker, active
  humans in the room, and device name to the front-end model as untrusted turn
  metadata in system context (without modifying the user transcript or rolling
  history), and forwards the human identity context to the delegated target
  agent.
- **Acknowledgment vs. completion:** A brief spoken acknowledgment means the
  request was dispatched to the target agent—not that the target agent
  succeeded.

## Conversation history and result delivery

- **Shared backend conversation:** When the target agent is an enrolled
  connector integration that supports shared backend conversation scopes,
  direct turns and delegated requests share the device's per-device backend
  conversation. Earlier direct turns are recorded before a delegated request
  runs.
- **Voice result playback:** Fast Delegator runs in Pipeline mode (not an
  OpenAI Live session). When a delegated result arrives while the original
  conversation is still open, Vauxr waits for a quiet gap after the
  acknowledgment and speaks the result in that conversation. If the
  conversation has already closed, Vauxr can announce the result on the same
  device connection while the route is still valid. Interrupted playback is not
  replayed, and old results are not sent to a replacement conversation.
