import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { setCsrf } from "../auth/api";
import SpeechSettings from "./SpeechSettings";

const view = {
  defaults: {
    stt_backend: "whisper",
    tts_backend: "piper",
    voices: { piper: "amy", kokoro: "af" },
  },
  overrides: {},
  effective: { stt_backend: "whisper", tts_backend: "piper", voice_id: "amy" },
  error: null,
  backends: [
    {
      id: "whisper",
      kind: "stt",
      model: "small",
      voices: [],
      readiness: "ready",
    },
    {
      id: "piper",
      kind: "tts",
      model: "piper-model",
      voices: ["amy", "sam"],
      readiness: "ready",
    },
    {
      id: "kokoro",
      kind: "tts",
      model: "kokoro-model",
      voices: ["af"],
      readiness: "unavailable",
    },
  ],
};
beforeEach(() => { vi.stubGlobal("ResizeObserver", class {observe() {} disconnect() {}}); });
afterEach(() => {
  vi.unstubAllGlobals();
  setCsrf("");
});

it("shows effective inheritance, availability, and model-scoped choices; resets all overrides", async () => {
  const fetcher = vi
    .fn()
    .mockImplementation(async () => ({ ok: true, json: async () => view }));
  vi.stubGlobal("fetch", fetcher);
  setCsrf("csrf-test");
  render(<SpeechSettings deviceId="a/b" />);
  expect(
    await screen.findByText("Effective: whisper / piper / amy"),
  ).toBeTruthy();
  expect(screen.getByText("kokoro · kokoro-model · unavailable")).toBeTruthy();
  expect(screen.queryByRole("option", { name: "af" })).toBeNull();
  expect(
    (screen.getByLabelText("TTS backend") as HTMLSelectElement).value,
  ).toBe("");
  fireEvent.change(screen.getByLabelText("Voice"), {
    target: { value: "sam" },
  });
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  expect(JSON.parse(fetcher.mock.calls[1][1].body)).toEqual({
    voices: { piper: "sam" },
  });
  await waitFor(() =>
    expect(
      (screen.getByText("Reset to defaults") as HTMLButtonElement).disabled,
    ).toBe(false),
  );
  fireEvent.click(screen.getByText("Reset to defaults"));
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(3));
  expect(fetcher.mock.calls[2][0]).toBe("/api/devices/a%2Fb/speech");
  expect(JSON.parse(fetcher.mock.calls[2][1].body)).toEqual({
    reset: true,
  });
  for (const [path, init] of fetcher.mock.calls) {
    expect(path).toBe("/api/devices/a%2Fb/speech");
    expect(init).toMatchObject({
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    });
    expect(init.headers.has("Authorization")).toBe(false);
    expect(init.headers.get("X-CSRF-Token")).toBe("csrf-test");
  }
});

it("refreshes inheritors and scopes voice controls after a global model change", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce({ ok: true, json: async () => view })
    .mockResolvedValue({
      ok: true,
      json: async () => ({
        ...view,
        defaults: { ...view.defaults, tts_backend: "kokoro" },
        effective: { ...view.effective, tts_backend: "kokoro", voice_id: "af" },
      }),
    });
  vi.stubGlobal("fetch", fetcher);
  render(<SpeechSettings deviceId="b" />);
  await screen.findByText("Effective: whisper / piper / amy");
  fireEvent.click(screen.getByRole("button", {name: "Refresh speech"}));
  await screen.findByText("Effective: whisper / kokoro / af");
  expect(screen.getByRole("option", { name: "af" })).toBeTruthy();
  expect(screen.queryByRole("option", { name: "amy" })).toBeNull();
});

it("reports authorization failure without offering edits", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValue({ ok: false, status: 401, json: async () => ({}) }),
  );
  render(<SpeechSettings />);
  expect((await screen.findByRole("alert")).textContent).toContain("401");
  expect(screen.queryByLabelText("TTS backend")).toBeNull();
});

it("handles an incompatible server response without crashing the panel", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue({ ok: true, json: async () => [] }),
  );
  render(<SpeechSettings />);
  expect((await screen.findByRole("alert")).textContent).toBe(
    "Invalid speech settings response",
  );
});

it.each([undefined, "device-a"])(
  "publishes scoped settings changes and refreshes for %s",
  async (deviceId) => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: true, json: async () => view }),
    );
    const changed = vi.fn();
    window.addEventListener("speech-settings-changed", changed);
    try {
      render(<SpeechSettings deviceId={deviceId} />);
      await screen.findByText("Effective: whisper / piper / amy");
      fireEvent.change(screen.getByLabelText("Voice"), {
        target: { value: "sam" },
      });
      await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
      expect(changed.mock.calls[0][0].detail).toEqual({
        source: "settings",
        scope: deviceId ? "device" : "global",
        deviceId,
      });
      await waitFor(() =>
        expect(screen.getByRole("button", {name: "Refresh speech"})).toBeEnabled(),
      );
      fireEvent.click(screen.getByRole("button", {name: "Refresh speech"}));
      await waitFor(() => expect(changed).toHaveBeenCalledTimes(2));
      expect(changed.mock.calls[1][0].detail).toEqual(
        changed.mock.calls[0][0].detail,
      );
    } finally {
      window.removeEventListener("speech-settings-changed", changed);
    }
  },
);

it.each([undefined, "phone-device"])(
  "keeps full long selections readable and model-scoped for %s",
  async (deviceId) => {
    const backend = "piper_household_provider_with_a_long_identifier";
    const model =
      "populated_model_name_that_does_not_fit_a_native_phone_select";
    const voice = "en_US_household_voice_with_a_long_model_scoped_identifier";
    const longView = {
      ...view,
      defaults: {
        ...view.defaults,
        tts_backend: backend,
        voices: { [backend]: voice },
      },
      effective: { ...view.effective, tts_backend: backend, voice_id: voice },
      backends: [
        ...view.backends,
        {
          id: backend,
          kind: "tts",
          model,
          voices: [voice],
          readiness: "unavailable",
        },
      ],
    };
    const fetcher = vi
      .fn()
      .mockResolvedValue({ ok: true, json: async () => longView });
    vi.stubGlobal("fetch", fetcher);
    render(<SpeechSettings deviceId={deviceId} />);
    const tts = await screen.findByRole("combobox", {
      name: "TTS backend",
      exact: true,
    });
    expect(tts).toHaveAccessibleDescription(
      deviceId
        ? `Selected: Inherit agent (${backend})`
        : `Selected: ${backend} · ${model} · unavailable`,
    );
    expect(
      screen.getByRole("combobox", { name: "Voice", exact: true }),
    ).toHaveAccessibleDescription(
      deviceId
        ? `Selected: Inherit model default (${voice})`
        : `Selected: ${voice}`,
    );
    fireEvent.change(
      screen.getByRole("combobox", { name: "Voice", exact: true }),
      { target: { value: voice } },
    );
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
    expect(JSON.parse(fetcher.mock.calls[1][1].body)).toEqual({
      voices: { [backend]: voice },
    });
  },
);

it("saves Live-only enablement and default atomically, retaining the draft on an actionable conflict", async () => {
  const policy = {
    agent_id: "agent",
    assigned: false,
    configured: true,
    integration_modes: ["standard", "realtime"],
    enabled_modes: ["standard", "realtime"],
    default_mode: "standard",
    available_modes: ["standard", "realtime"],
    capabilities_known: false,
    conflict: null,
    agents: [{ id: "agent", name: "Household" }],
  };
  const fetcher = vi
    .fn()
    .mockResolvedValue({ ok: true, json: async () => ({ ...view, policy }) });
  vi.stubGlobal("fetch", fetcher);
  render(<SpeechSettings agentId="agent" />);
  const pipeline = await screen.findByLabelText("Enable Pipeline");
  fireEvent.click(pipeline);
  fireEvent.click(screen.getByRole("tab", {name: "Live"}));
  fireEvent.click(screen.getByRole("button", {name: "Default Live"}));
  fetcher.mockResolvedValueOnce({
    ok: false,
    status: 409,
    json: async () => ({
      error: "kitchen-speaker: reset its Pipeline override",
    }),
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Save pipeline configuration" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "kitchen-speaker: reset its Pipeline override",
  );
  fireEvent.click(screen.getByRole("tab", {name: "Pipeline"}));
  expect(screen.getByRole("button", {name: "Enable Pipeline"})).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(screen.getByRole("tab", {name: "Live"}));
  expect(screen.getByRole("button", {name: "Default Live"})).toHaveAttribute("aria-pressed", "true");
  expect(JSON.parse(fetcher.mock.calls[1][1].body)).toEqual({
    enabled_modes: ["realtime"],
    default_mode: "realtime",
  });
  expect(fetcher.mock.calls[1][0]).toBe("/api/agents/agent/speech");
  fireEvent.click(screen.getByLabelText("Enable Live"));
  expect(
    screen.getByRole("button", { name: "Save pipeline configuration" }),
  ).toBeEnabled();
  expect(screen.getByText(/Chat-only · No voice modes enabled/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Save pipeline configuration" }));
  await waitFor(() => expect(JSON.parse(fetcher.mock.calls[2][1].body)).toEqual({
    enabled_modes: [], default_mode: null,
  }));
});

it("offers explicit assignment with reset and never discards overrides after a rejected assignment", async () => {
  const policy = {
    agent_id: "old",
    assigned: true,
    configured: true,
    integration_modes: ["standard", "realtime"],
    enabled_modes: ["standard"],
    default_mode: "standard",
    available_modes: ["standard"],
    capabilities_known: true,
    conflict: null,
    agents: [
      { id: "old", name: "Household" },
      { id: "new", name: "Workshop" },
    ],
  };
  const fetcher = vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({ ...view, policy, overrides: { mode: "standard" } }),
  });
  vi.stubGlobal("fetch", fetcher);
  render(<SpeechSettings deviceId="speaker" />);
  const assignment = await screen.findByLabelText("Assigned agent");
  fireEvent.change(assignment, { target: { value: "new" } });
  fetcher.mockResolvedValueOnce({
    ok: false,
    status: 409,
    json: async () => ({
      error: "speaker: incompatible override. Reset or change it.",
    }),
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Save agent assignment" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "incompatible override",
  );
  expect(assignment).toHaveValue("new");
  expect(screen.getByLabelText("Voice mode")).toHaveValue("pipeline");
  fireEvent.click(
    screen.getByLabelText("Reset voice overrides when assigning"),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Save agent assignment" }),
  );
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(3));
  expect(JSON.parse(fetcher.mock.calls[2][1].body)).toEqual({
    agent_id: "new",
    reset: true,
  });
});

it("stages a disabled Live provider and saves provider, voice, enablement and default in one request", async () => {
  const policy = {
    agent_id: "agent",
    assigned: false,
    configured: true,
    integration_modes: ["standard", "realtime"],
    enabled_modes: ["standard"],
    default_mode: "standard",
    available_modes: ["standard"],
    capabilities_known: true,
    conflict: null,
    agents: [{ id: "agent", name: "Household" }],
  };
  const live = {
    id: "live-provider",
    kind: "realtime",
    model: "live-model",
    voices: ["sage", "ash"],
    readiness: "unavailable",
  };
  const fetcher = vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({
      ...view,
      policy,
      backends: [...view.backends, live],
    }),
  });
  vi.stubGlobal("fetch", fetcher);
  render(<SpeechSettings agentId="agent" />);
  await screen.findByLabelText("Enable Pipeline");
  fireEvent.click(screen.getByRole("tab", {name: "Live"}));
  fireEvent.click(screen.getByRole("button", {name: "Edit Realtime Provider"}));
  fireEvent.click(screen.getByRole("radio", {name: /live-provider/}));
  fireEvent.click(screen.getByRole("radio", {name: "ash", exact: true}));
  expect(fetcher).toHaveBeenCalledTimes(1); // Provider preparation is not an enablement request.
  expect(screen.queryByRole("dialog", {name: "Realtime Provider settings"})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: "Edit Realtime Provider"}));
  expect(screen.getByRole("radio", {name: /live-provider/})).toBeChecked();
  expect(screen.getByRole("radio", {name: "ash", exact: true})).toBeChecked();
  fireEvent.click(screen.getByRole("button", {name: "Close entity settings"}));
  fireEvent.click(screen.getByRole("tab", {name: "Pipeline"}));
  fireEvent.click(screen.getByLabelText("Enable Pipeline"));
  fireEvent.click(screen.getByRole("tab", {name: "Live"}));
  fireEvent.click(screen.getByLabelText("Enable Live"));
  fireEvent.click(screen.getByRole("tab", {name: "Live"}));
  fireEvent.click(screen.getByRole("button", {name: "Default Live"}));
  fetcher.mockResolvedValueOnce({
    ok: false,
    status: 409,
    json: async () => ({ error: "D1: reconnect with WebRTC first" }),
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Save pipeline configuration" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "D1: reconnect with WebRTC first",
  );
  fireEvent.click(screen.getByRole("button", {name: "Edit Realtime Provider"}));
  expect(screen.getByRole("radio", {name: /live-provider/})).toBeChecked();
  expect(screen.getByRole("radio", {name: "ash", exact: true})).toBeChecked();
  fireEvent.click(screen.getByRole("button", {name: "Close entity settings"}));
  fireEvent.click(screen.getByRole("tab", {name: "Pipeline"}));
  expect(screen.getByLabelText("Enable Pipeline")).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(screen.getByRole("tab", {name: "Live"}));
  expect(JSON.parse(fetcher.mock.calls[1][1].body)).toEqual({
    realtime_backend: "live-provider",
    realtime_voice: "ash",
    enabled_modes: ["realtime"],
    default_mode: "realtime",
  });
  fetcher.mockResolvedValueOnce({
    ok: true,
    json: async () => ({
      ...view,
      defaults: {
        ...view.defaults,
        mode: "realtime",
        realtime_backend: "live-provider",
        realtime_voice: "ash",
      },
      voice: {
        mode: "realtime",
        realtime_backend: "live-provider",
        realtime_model: "live-model",
        realtime_voice: "ash",
      },
      policy: {
        ...policy,
        enabled_modes: ["realtime"],
        default_mode: "realtime",
      },
      backends: [...view.backends, live],
    }),
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Save pipeline configuration" }),
  );
  await screen.findByText(/Pipeline configuration saved/);
  fireEvent.click(screen.getByRole("button", {name: "Edit Realtime Provider"}));
  expect(screen.getByRole("radio", {name: /live-provider/})).toBeChecked();
  expect(screen.getByRole("radio", {name: "ash", exact: true})).toBeChecked();
  expect(screen.getByRole("button", {name: "Default Live"})).toHaveAttribute("aria-pressed", "true");
});

const previewPolicy = {
  agent_id: "agent", assigned: false, configured: true,
  integration_modes: ["standard", "realtime"], enabled_modes: ["standard"],
  default_mode: "standard", available_modes: ["standard"],
  capabilities_known: true, conflict: null, agents: [{id: "agent", name: "Household"}],
};
it("navigates provider tabs by keyboard and disables disconnected previews", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ok: true, json: async () => ({...view, policy: previewPolicy})}));
  render(<SpeechSettings agentId="agent" agentName="Workshop" />);
  fireEvent.click(await screen.findByRole("button", {name: "Edit Text To Speech"}));
  expect(screen.getByRole("button", {name: "Test selected voice"})).toBeDisabled();
  fireEvent.click(screen.getByRole("button", {name: "Close entity settings"}));
  const pipeline = screen.getByRole("tab", {name: "Pipeline"});
  fireEvent.keyDown(pipeline, {key: "End"});
  expect(screen.getByRole("tab", {name: "Live"})).toHaveFocus();
  fireEvent.click(screen.getByRole("button", {name: "Edit Realtime Provider"}));
  expect(screen.getByText(/samples are available for Pipeline/)).toBeVisible();
  fireEvent.keyDown(screen.getByRole("dialog"), {key: "Escape"});
  fireEvent.keyDown(screen.getByRole("tab", {name: "Live"}), {key: "ArrowRight"});
  expect(pipeline).toHaveFocus();
});
it("cancels preview on draft selection change without persisting selection", async () => {
  let signal: AbortSignal | undefined;
  const fetcher = vi.fn().mockImplementation(async (path, init) => {
    if (path === "/api/speech/preview") { signal = init.signal; return new Promise(() => {}); }
    return {ok: true, json: async () => ({...view, policy: previewPolicy})};
  });
  vi.stubGlobal("fetch", fetcher);
  render(<SpeechSettings agentId="agent" browserDeviceId="browser" browserConnected browserCredential={() => "browser-proof"} />);
  fireEvent.click(await screen.findByRole("button", {name: "Edit Text To Speech"}));
  fireEvent.click(screen.getByRole("button", {name: "Test selected voice"}));
  expect(JSON.parse(fetcher.mock.calls[1][1].body)).toEqual({device_id: "browser", tts_backend: "piper", voice: "amy"});
  expect(new Headers(fetcher.mock.calls[1][1].headers).get("X-Vauxr-Browser")).toBe("browser-proof");
  fireEvent.click(screen.getByRole("radio", {name: "sam", exact: true}));
  expect(signal?.aborted).toBe(true);
  expect(fetcher).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole("button", {name: "Stop"})).toBeNull();
});
it("reports preview errors and disables unavailable providers", async () => {
  const fetcher = vi.fn().mockResolvedValue({ok: true, json: async () => ({...view, policy: previewPolicy})});
  vi.stubGlobal("fetch", fetcher);
  render(<SpeechSettings agentId="agent" browserDeviceId="browser" browserConnected browserCredential={() => "browser-proof"} />);
  fireEvent.click(await screen.findByRole("button", {name: "Edit Text To Speech"}));
  const test = screen.getByRole("button", {name: "Test selected voice"});
  fetcher.mockResolvedValueOnce({ok: false, status: 503, json: async () => ({error: "Synthesis unavailable"})});
  fireEvent.click(test);
  expect(await screen.findByText("Synthesis unavailable")).toBeVisible();
  fireEvent.click(screen.getByRole("radio", {name: /kokoro/}));
  expect(test).toBeDisabled();
});
it.each([false, true])("cleans up local playback on disconnect and reports playback rejection (%s)", async (reject) => {
  const pause = vi.fn();
  const play = reject ? vi.fn().mockRejectedValue(new Error("Playback denied")) : vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("Audio", class {pause = pause; play = play;});
  const originalCreate = URL.createObjectURL;
  const originalRevoke = URL.revokeObjectURL;
  const revoke = vi.fn();
  URL.createObjectURL = vi.fn().mockReturnValue("blob:sample");
  URL.revokeObjectURL = revoke;
  try {
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async path => path === "/api/speech/preview"
      ? {ok: true, blob: async () => new Blob(["wav"], {type: "audio/wav"})}
      : {ok: true, json: async () => ({...view, policy: previewPolicy})}));
    const {rerender} = render(<SpeechSettings agentId="agent" browserDeviceId="browser" browserConnected browserCredential={() => "browser-proof"} />);
    fireEvent.click(await screen.findByRole("button", {name: "Edit Text To Speech"}));
  fireEvent.click(screen.getByRole("button", {name: "Test selected voice"}));
    await screen.findByText(reject ? "Playback denied" : "Playing in this browser.");
    expect(play).toHaveBeenCalledTimes(1);
    rerender(<SpeechSettings agentId="agent" browserDeviceId="browser" browserConnected={false} browserCredential={() => "browser-proof"} />);
    expect(pause).toHaveBeenCalled();
    expect(revoke).toHaveBeenCalledWith("blob:sample");
  } finally {
    URL.createObjectURL = originalCreate;
    URL.revokeObjectURL = originalRevoke;
  }
});

it("recovers initial load failure through the accessible refresh action", async () => {
  const fetcher = vi.fn().mockRejectedValueOnce(new Error("Offline")).mockResolvedValue({ok:true,json:async()=>view});
  vi.stubGlobal("fetch", fetcher);
  render(<SpeechSettings />);
  fireEvent.click(await screen.findByRole("button", {name:"Retry voice configuration"}));
  await screen.findByLabelText("TTS backend");
  expect(fetcher).toHaveBeenCalledTimes(2);
});

it("stages an agent model profile with voice settings, reports partial save and retries without discarding edits", async () => {
  let rejectSpeech = true;
  const fetcher = vi.fn().mockImplementation(async (path, init) => {
    if (path === "/api/settings/providers") return {ok: true, json: async () => ({profiles: [
      {id: "local", name: "Household local", provider: "ollama", model: "local-model"},
      {id: "openai-luna", name: "OpenAI Luna", provider: "openai", model: "gpt-6-luna"},
      {id: "unsupported", name: "Anthropic", provider: "anthropic", model: "claude"},
    ]})};
    if (path === "/api/agents/agent/runtime") return {ok: true, json: async () => ({provider: "ollama", model: "direct-model"})};
    if (init?.method === "PATCH" && rejectSpeech) return {ok: false, status: 409, json: async () => ({error: "Device override conflict"})};
    return {ok: true, json: async () => ({...view, policy: previewPolicy})};
  });
  vi.stubGlobal("fetch", fetcher);
  render(<SpeechSettings agentId="agent" agentType="support" agentName="Support"/>);
  fireEvent.click(await screen.findByRole("button", {name: "Edit Support"}));
  const luna = await screen.findByRole("radio", {name: /OpenAI Luna/});
  expect(luna).not.toBeDisabled();
  expect(screen.getByRole("radio", {name: /Household local/})).not.toBeDisabled();
  expect(screen.getByRole("radio", {name: /Anthropic/})).toBeDisabled();
  fireEvent.click(luna);
  expect(screen.queryByRole("dialog", {name: "Support settings"})).not.toBeInTheDocument();
  expect(screen.getByRole("button", {name: "Edit Support"})).toHaveFocus();
  fireEvent.click(screen.getByRole("button", {name: "Edit Text To Speech"}));
  fireEvent.click(screen.getByRole("radio", {name: "sam", exact: true}));
  expect(screen.queryByRole("dialog", {name: "Text To Speech settings"})).not.toBeInTheDocument();
  expect(fetcher.mock.calls.filter(([, init]) => ["PATCH", "POST"].includes(init?.method))).toHaveLength(0);
  fireEvent.click(screen.getByRole("button", {name: "Save pipeline configuration"}));
  await screen.findByText(/agent model profile was saved, but voice settings were not/);
  const writes = fetcher.mock.calls.filter(([, init]) => ["PATCH", "POST"].includes(init?.method));
  expect(writes.map(([path]) => path)).toEqual(["/api/agents/agent/runtime", "/api/agents/agent/speech"]);
  expect(JSON.parse(writes[0][1].body)).toEqual({profile_id: "openai-luna"});
  expect(JSON.parse(writes[1][1].body)).toEqual({voices: {piper: "sam"}, enabled_modes: ["standard"], default_mode: "standard"});
  rejectSpeech = false;
  fireEvent.click(screen.getByRole("button", {name: "Save pipeline configuration"}));
  await screen.findByText(/Pipeline configuration saved/);
  expect(screen.queryByText(/agent model profile was saved, but voice settings were not/)).toBeNull();
});


it("does not leave a saved confirmation on a newly changed graph policy", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ok:true,json:async()=>({...view,policy:previewPolicy})}));
  render(<SpeechSettings agentId="agent"/>);
  fireEvent.click(await screen.findByRole("button", {name:"Save pipeline configuration"}));
  await screen.findByText(/Pipeline configuration saved/);
  fireEvent.click(screen.getByRole("button", {name:"Enable Pipeline"}));
  expect(screen.getByText("Unsaved pipeline changes.")).toBeVisible();
  expect(screen.queryByText(/Pipeline configuration saved/)).toBeNull();
});

it("signals modal success only after a completed save and keeps rejected edits open", async () => {
  const onSaved=vi.fn();
  let finish: (response: unknown)=>void = ()=>{};
  vi.stubGlobal("fetch",vi.fn((_path,init)=>init?.method==="PATCH" ? new Promise(resolve=>{finish=resolve;}) : Promise.resolve({ok:true,json:async()=>({...view,policy:previewPolicy})})));
  render(<SpeechSettings agentId="agent" onSaved={onSaved}/>);
  fireEvent.click(await screen.findByRole("button",{name:"Save pipeline configuration"}));
  expect(screen.getByText("Saving pipeline configuration…")).toBeVisible();
  expect(onSaved).not.toHaveBeenCalled();
  finish({ok:false,status:409,json:async()=>({error:"Assigned device requires Live"})});
  expect(await screen.findByRole("alert")).toHaveTextContent("Assigned device requires Live");
  expect(onSaved).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button",{name:"Save pipeline configuration"}));
  finish({ok:true,json:async()=>({...view,policy:previewPolicy})});
  await waitFor(()=>expect(onSaved).toHaveBeenCalledTimes(1));
});

it("starts the agent pipeline editor on the legacy realtime default", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
    ok: true, json: async () => ({...view, policy: {
      ...view.policy, integration_modes:["standard","realtime"], enabled_modes:["standard","realtime"],
      default_mode:"realtime", available_modes:["standard","realtime"],
    }}),
  }));
  render(<SpeechSettings agentId="agent" />);
  expect(await screen.findByRole("tab", {name:"Live", selected:true})).toBeVisible();
});

it("renders generic downstream target nodes for agent_target fields and saves selections via instance settings API", async () => {
  const schema = [
    { key: "model_profile", label: "Model profile", type: "model_profile" as const, required: false, choices: [] },
    { key: "primary_target", label: "Primary target", type: "agent_target" as const, required: false, choices: [] },
    { key: "fallback_target", label: "Fallback target", type: "agent_target" as const, required: false, choices: [] },
  ];
  let savedValues: Record<string, string> = { primary_target: "deep-1", fallback_target: "" };
  const fetcher = vi.fn().mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/api/plugins/custom-router/instances/router-1/settings") {
      if (init?.method === "PUT") {
        const parsed = JSON.parse(String(init.body));
        savedValues = { ...savedValues, ...parsed.values };
      }
      return {
        ok: true,
        json: async () => ({
          plugin_id: "custom-router",
          instance_id: "router-1",
          fields: schema,
          values: savedValues,
          secrets: {},
          options: {
            agent_targets: [
              { id: "router-1", name: "Self Router", kind: "agent" },
              { id: "deep-1", name: "Deep Assistant", kind: "agent" },
              { id: "oc-1", name: "External Connector", kind: "connector" },
            ],
          },
        }),
      };
    }
    return { ok: true, json: async () => ({ ...view, policy: previewPolicy }) };
  });
  vi.stubGlobal("fetch", fetcher);

  render(
    <SpeechSettings
      agentId="router-1"
      agentType="custom-router"
      pluginId="custom-router"
      instanceSettingsSchema={schema}
      agentName="Self Router"
    />,
  );

  const primaryBtn = await screen.findByRole("button", { name: "Edit Primary target" });
  expect(primaryBtn).toHaveTextContent("Deep Assistant");
  const fallbackBtn = screen.getByRole("button", { name: "Edit Fallback target" });
  expect(fallbackBtn).toHaveTextContent("Not configured");

  fireEvent.click(fallbackBtn);
  expect(await screen.findByRole("dialog", { name: "Fallback target settings" })).toBeVisible();
  expect(screen.queryByRole("radio", { name: /Self Router/ })).toBeNull();
  const extChoice = screen.getByRole("radio", { name: /External Connector/ });
  fireEvent.click(extChoice);

  await waitFor(() => expect(screen.getByRole("button", { name: "Edit Fallback target" })).toHaveTextContent("External Connector"));
  const putCall = fetcher.mock.calls.find(([p, init]) => p === "/api/plugins/custom-router/instances/router-1/settings" && init?.method === "PUT");
  expect(JSON.parse(String(putCall?.[1]?.body))).toEqual({
    values: { fallback_target: "oc-1" },
    secrets: {},
    clear_secrets: [],
  });
});

it("auto-closes STT and voice popovers on selection while keeping multi-voice backend switches open", async () => {
  const multiView = {
    ...view,
    backends: [
      ...view.backends,
      {id: "whisper-gpu", kind: "stt", provider_id: "hush", model: "voxtral", voices: [], voice_source: "none", readiness: "ready", available: true},
    ],
    policy: previewPolicy,
  };
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ok: true, json: async () => multiView}));
  render(<SpeechSettings agentId="agent" />);

  fireEvent.click(await screen.findByRole("button", {name: "Edit Speech To Text"}));
  const sttDialog = screen.getByRole("dialog", {name: "Speech To Text settings"});
  expect(sttDialog).toHaveAttribute("data-state", "open");
  fireEvent.click(screen.getByRole("radio", {name: /whisper-gpu/}));
  expect(screen.queryByRole("dialog", {name: "Speech To Text settings"})).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", {name: "Edit Text To Speech"}));
  fireEvent.click(screen.getByRole("radio", {name: /kokoro/}));
  expect(screen.queryByRole("dialog", {name: "Text To Speech settings"})).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", {name: "Edit Text To Speech"}));
  fireEvent.click(screen.getByRole("radio", {name: /piper/}));
  expect(screen.getByRole("dialog", {name: "Text To Speech settings"})).toBeInTheDocument();
  fireEvent.click(screen.getByRole("radio", {name: "sam", exact: true}));
  expect(screen.queryByRole("dialog", {name: "Text To Speech settings"})).not.toBeInTheDocument();
});

it("renders automatic Local and Cloud pills on pipeline cards, speech popovers, and model profile choices", async () => {
  const localityView = {
    ...view,
    backends: [
      {id: "whisper", kind: "stt", model: "small", voices: [], readiness: "ready", locality: "local"},
      {id: "openai-stt", kind: "stt", model: "gpt-4o-transcribe", voices: [], readiness: "ready", locality: "cloud"},
      {id: "piper", kind: "tts", model: "piper-model", voices: ["amy"], readiness: "ready", locality: "local"},
      {id: "openai-tts", kind: "tts", model: "gpt-4o-mini-tts", voices: ["marin"], readiness: "ready", locality: "cloud"},
    ],
    policy: previewPolicy,
  };
  vi.stubGlobal("fetch", vi.fn().mockImplementation(async (url: string) => {
    if (url === "/api/settings/providers") {
      return {
        ok: true,
        json: async () => ({
          provider_specs: [
            {id: "ollama", protocol: "ollama"},
            {id: "openai", protocol: "openai"},
          ],
          profiles: [
            {id: "local-llm", name: "Local Ollama", provider: "ollama", endpoint: "http://ollama:11434", model: "llama3.2", locality: "local"},
            {id: "cloud-llm", name: "Cloud OpenAI", provider: "openai", endpoint: "https://api.openai.com", model: "gpt-4o-mini", locality: "cloud"},
          ],
        }),
      };
    }
    if (url.endsWith("/runtime")) {
      return {ok: true, json: async () => ({profile_id: "local-llm", provider: "ollama", model: "llama3.2"})};
    }
    return {ok: true, json: async () => localityView};
  }));

  render(<SpeechSettings agentId="agent" agentType="builtin" agentName="Assistant" />);

  const sttBtn = await screen.findByRole("button", {name: "Edit Speech To Text"});
  const sttEntity = sttBtn.closest(".pipeline-entity")!;
  expect(sttEntity.querySelector('[data-locality="local"]')?.textContent).toBe("Local");

  fireEvent.click(sttBtn);
  const sttDialog = screen.getByRole("dialog", {name: "Speech To Text settings"});
  expect(sttDialog.querySelector('[data-locality="local"]')?.textContent).toBe("Local");
  expect(sttDialog.querySelector('[data-locality="cloud"]')?.textContent).toBe("Cloud");
  fireEvent.click(screen.getByRole("button", {name: "Close entity settings"}));

  fireEvent.click(screen.getByRole("button", {name: "Edit Assistant"}));
  const agentDialog = await screen.findByRole("dialog", {name: "Assistant settings"});
  await waitFor(() => expect(agentDialog.querySelector('[data-locality="cloud"]')).toBeTruthy());
  expect(agentDialog.querySelector('[data-locality="local"]')?.textContent).toBe("Local");
  expect(agentDialog.querySelector('[data-locality="cloud"]')?.textContent).toBe("Cloud");
});

it("filters Agent LLM popover strictly to llm models and excludes speech-only providers", async () => {
  vi.stubGlobal("fetch", vi.fn().mockImplementation(async (url: string) => {
    if (url === "/api/settings/providers") {
      return {
        ok: true,
        json: async () => ({
          provider_specs: [
            {id: "openai", protocol: "openai"},
            {id: "openai-compatible", protocol: "openai"},
          ],
          profiles: [
            {
              id: "speech-only",
              name: "Speech Engine",
              provider: "openai-compatible",
              endpoint: "https://api.vauxr.ai/v1",
              model: "",
              models: [
                {id: "parakeet-tdt-0.6b-v3-gpu", kind: "stt", voices: []},
                {id: "kokoro-82m", kind: "tts", voices: ["af_heart"]},
              ],
              locality: "cloud",
            },
            {
              id: "multi-oa",
              name: "OpenAI",
              provider: "openai",
              endpoint: "https://api.openai.com",
              model: "gpt-4o-mini",
              models: [
                {id: "gpt-4o-mini", kind: "llm", voices: []},
                {id: "gpt-4o", kind: "llm", voices: []},
                {id: "gpt-4o-mini-tts", kind: "tts", voices: ["marin"]},
              ],
              locality: "cloud",
            },
          ],
        }),
      };
    }
    if (url.endsWith("/runtime")) {
      return {ok: true, json: async () => ({profile_id: "multi-oa:gpt-4o-mini"})};
    }
    return {ok: true, json: async () => ({...view, policy: previewPolicy})};
  }));

  render(<SpeechSettings agentId="agent" agentType="builtin" agentName="Assistant" />);
  fireEvent.click(await screen.findByRole("button", {name: "Edit Assistant"}));
  const agentDialog = await screen.findByRole("dialog", {name: "Assistant settings"});

  await waitFor(() => expect(agentDialog.textContent).toContain("gpt-4o-mini"));
  expect(agentDialog.textContent).toContain("gpt-4o");
  expect(agentDialog.textContent).not.toContain("Speech Engine");
  expect(agentDialog.textContent).not.toContain("parakeet-tdt-0.6b-v3-gpu");
  expect(agentDialog.textContent).not.toContain("kokoro-82m");
  expect(agentDialog.textContent).not.toContain("gpt-4o-mini-tts");
});
