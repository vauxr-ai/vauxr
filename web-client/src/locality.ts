export type EndpointLocality = "local" | "cloud";

const LOCAL_SUFFIXES = [".local", ".lan", ".internal", ".localhost"] as const;

function parseIpv4Octets(host: string): [number, number, number, number] | null {
  const parts = host.split(".");
  if (parts.length !== 4) return null;
  const octets: number[] = [];
  for (const part of parts) {
    if (!/^(0|[1-9][0-9]{0,2})$/.test(part)) return null;
    const n = Number(part);
    if (n < 0 || n > 255) return null;
    octets.push(n);
  }
  return octets as [number, number, number, number];
}

function isLocalIpv4(octets: [number, number, number, number]): boolean {
  const [a, b] = octets;
  if (a === 0 || a === 127) return true; // Unspecified / loopback (127.0.0.0/8)
  if (a === 10) return true; // RFC1918 10.0.0.0/8
  if (a === 172 && b >= 16 && b <= 31) return true; // RFC1918 172.16.0.0/12
  if (a === 192 && b === 168) return true; // RFC1918 192.168.0.0/16
  if (a === 169 && b === 254) return true; // Link-local 169.254.0.0/16
  if (a === 100 && b >= 64 && b <= 127) return true; // Tailscale CGNAT 100.64.0.0/10
  return false;
}

function expandIpv6(host: string): number[] | null {
  if (!host.includes(":")) return null;
  const doubleColons = host.split("::");
  if (doubleColons.length > 2) return null;

  const parseSide = (side: string): number[] | null => {
    if (!side) return [];
    const tokens = side.split(":");
    const groups: number[] = [];
    for (let i = 0; i < tokens.length; i += 1) {
      const token = tokens[i];
      if (i === tokens.length - 1 && token.includes(".")) {
        const ipv4 = parseIpv4Octets(token);
        if (!ipv4) return null;
        groups.push((ipv4[0] << 8) | ipv4[1], (ipv4[2] << 8) | ipv4[3]);
      } else {
        if (!/^[0-9a-f]{1,4}$/.test(token)) return null;
        groups.push(parseInt(token, 16));
      }
    }
    return groups;
  };

  const left = parseSide(doubleColons[0]);
  if (!left) return null;
  if (doubleColons.length === 1) {
    return left.length === 8 ? left : null;
  }
  const right = parseSide(doubleColons[1]);
  if (!right) return null;
  const missing = 8 - (left.length + right.length);
  if (missing < 1) return null;
  return [...left, ...Array<number>(missing).fill(0), ...right];
}

function isLocalIpv6(groups: number[]): boolean {
  const allZeroPrefix =
    groups[0] === 0 &&
    groups[1] === 0 &&
    groups[2] === 0 &&
    groups[3] === 0 &&
    groups[4] === 0;
  // Unspecified :: or loopback ::1
  if (allZeroPrefix && groups[5] === 0 && groups[6] === 0 && (groups[7] === 0 || groups[7] === 1)) {
    return true;
  }
  // IPv4-mapped IPv6 ::ffff:a.b.c.d
  if (allZeroPrefix && groups[5] === 0xffff) {
    return isLocalIpv4([
      (groups[6] >> 8) & 0xff,
      groups[6] & 0xff,
      (groups[7] >> 8) & 0xff,
      groups[7] & 0xff,
    ]);
  }
  // Link-local fe80::/10
  if ((groups[0] & 0xffc0) === 0xfe80) return true;
  // Unique local address fc00::/7
  if ((groups[0] & 0xfe00) === 0xfc00) return true;
  return false;
}

function extractHost(value: string): string {
  const raw = value.trim();
  if (!raw) return "";
  // Handle bare IPv6 literals before URL parsing, which requires brackets.
  if (!raw.includes("://") && !raw.includes("/") && !raw.startsWith("[") && (raw.match(/:/g)?.length ?? 0) >= 2) {
    const bare = raw.split("%", 1)[0].toLowerCase();
    if (expandIpv6(bare)) return bare;
  }
  // Strip IPv6 zone index inside bracketed URLs (e.g. http://[fe80::1%eth0]:8080)
  // because WHATWG URL rejects unescaped "%" inside IPv6 literals.
  const sanitized = raw.replace(/\[([^\]]+)%[^\]]+\]/, "[$1]");
  const candidate = sanitized.includes("://") ? sanitized : `http://${sanitized}`;
  try {
    const parsed = new URL(candidate);
    let host = parsed.hostname.trim().toLowerCase().replace(/\.$/, "");
    if (host.startsWith("[") && host.endsWith("]")) {
      host = host.slice(1, -1);
    }
    if (host.includes("%")) {
      host = host.split("%", 1)[0];
    }
    return host;
  } catch {
    return "";
  }
}

/**
 * Automatically classify a model or speech endpoint URL / hostname as
 * `"local"` or `"cloud"`. Returns `null` when empty or unparseable.
 */
export function classifyEndpointLocality(value: string | null | undefined): EndpointLocality | null {
  if (!value) return null;
  const host = extractHost(value);
  if (!host) return null;

  const ipv4 = parseIpv4Octets(host);
  if (ipv4) return isLocalIpv4(ipv4) ? "local" : "cloud";

  const ipv6 = expandIpv6(host);
  if (ipv6) return isLocalIpv6(ipv6) ? "local" : "cloud";

  if (host === "localhost" || LOCAL_SUFFIXES.some((suffix) => host.endsWith(suffix))) {
    return "local";
  }

  // Single-label hostnames (e.g. Docker Compose service names: whisper, kokoro, ollama)
  if (!host.includes(".") && !host.includes(":")) {
    return "local";
  }

  return "cloud";
}

export function localityLabel(locality: EndpointLocality | null | undefined): "Local" | "Cloud" | null {
  if (locality === "local") return "Local";
  if (locality === "cloud") return "Cloud";
  return null;
}

export function resolveLocality(
  explicit: EndpointLocality | null | undefined,
  endpointOrHost?: string | null,
): EndpointLocality | null {
  if (explicit === "local" || explicit === "cloud") return explicit;
  return classifyEndpointLocality(endpointOrHost);
}
