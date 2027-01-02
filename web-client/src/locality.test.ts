import { describe, expect, it } from "vitest";
import { classifyEndpointLocality, localityLabel, resolveLocality } from "./locality";

describe("classifyEndpointLocality", () => {
  it.each([
    // Loopback
    "localhost",
    "LOCALHOST",
    "localhost:11434",
    "http://localhost:11434/v1",
    "http://sub.localhost:8080",
    "127.0.0.1",
    "http://127.0.0.1:8000/v1",
    "127.255.255.254",
    "::1",
    "http://[::1]:11434/api",
    "0.0.0.0",
    // RFC1918 private IPv4
    "10.0.0.1",
    "http://10.99.0.3:8080/v1",
    "172.16.0.1",
    "172.31.255.254",
    "192.168.1.50",
    "https://192.168.0.10:8443/v1",
    // Link-local IPv4 and IPv6
    "169.254.1.1",
    "fe80::1",
    "http://[fe80::1%eth0]:8080",
    // IPv6 ULA & IPv4-mapped local
    "fd12:3456:789a::1",
    "::ffff:127.0.0.1",
    "::ffff:10.0.0.5",
    // Tailscale CGNAT 100.64.0.0/10
    "100.64.0.1",
    "http://100.101.202.5:11434",
    "100.127.255.254",
    // Local domain suffixes
    "gpu.local",
    "http://ollama.local:11434",
    "whisper.lan",
    "tts.internal",
    "host.docker.internal",
    "my-box.local.",
    // Single-label Docker service hostnames
    "whisper",
    "kokoro",
    "ollama",
    "http://ollama:11434/v1",
    "parakeet",
  ])("classifies %s as local", (endpoint) => {
    expect(classifyEndpointLocality(endpoint)).toBe("local");
  });

  it.each([
    "api.openai.com",
    "https://api.openai.com/v1",
    "https://api.vauxr.ai/v1",
    "https://openrouter.ai/api/v1",
    "https://api.anthropic.com",
    "https://generativelanguage.googleapis.com",
    "8.8.8.8",
    "https://1.1.1.1/v1",
    "https://[2606:4700:4700::1111]/v1",
    "::ffff:8.8.8.8",
    // Boundaries outside private / CGNAT ranges
    "100.63.255.255",
    "100.128.0.1",
    "172.15.255.255",
    "172.32.0.1",
    "192.169.0.1",
    "11.0.0.1",
  ])("classifies %s as cloud", (endpoint) => {
    expect(classifyEndpointLocality(endpoint)).toBe("cloud");
  });

  it.each([null, undefined, "", "   ", "http://"])("returns null for %s", (endpoint) => {
    expect(classifyEndpointLocality(endpoint)).toBeNull();
  });

  it("formats labels and resolves explicit vs inferred locality", () => {
    expect(localityLabel("local")).toBe("Local");
    expect(localityLabel("cloud")).toBe("Cloud");
    expect(localityLabel(null)).toBeNull();
    expect(resolveLocality("local", "https://api.openai.com")).toBe("local");
    expect(resolveLocality(undefined, "https://api.openai.com")).toBe("cloud");
    expect(resolveLocality(null, "http://192.168.1.5:11434")).toBe("local");
  });
});
