/**
 * Pluggable credential and pending-enrollment storage for @vauxr/sdk.
 *
 * Core types and the in-memory store have no browser-only dependencies and work
 * in both browsers and Node 20+. The browser IndexedDB store accesses
 * globalThis.indexedDB lazily on first call.
 */

export interface DeviceIdentity {
  privateKey: CryptoKey;
  publicKey: string;
  deviceId: string;
  origin: string;
  serverId?: string;
  token?: string;
  operationId?: string;
  enrolled?: boolean;
  pendingRedemption?: Record<string, unknown>;
}

/**
 * Minimal async-capable store for device identity, bearer credentials, and
 * pending enrollment state.
 */
export interface CredentialStore {
  get(): Promise<DeviceIdentity | undefined>;
  set(identity: DeviceIdentity): Promise<void>;
  clear(): Promise<void>;
}

/** In-memory CredentialStore for tests, headless runtimes, and ephemeral sessions. */
export function createMemoryCredentialStore(
  initial?: DeviceIdentity,
): CredentialStore {
  let current: DeviceIdentity | undefined = initial ? { ...initial } : undefined;
  return {
    async get() {
      return current ? { ...current } : undefined;
    },
    async set(identity: DeviceIdentity) {
      current = { ...identity };
    },
    async clear() {
      current = undefined;
    },
  };
}

export interface BrowserCredentialStoreOptions {
  dbName?: string;
  storeName?: string;
  key?: string;
  indexedDB?: IDBFactory;
}

/**
 * Default browser IndexedDB CredentialStore with strict transaction durability
 * and post-write readback verification.
 */
export function createBrowserCredentialStore(
  options: BrowserCredentialStoreOptions = {},
): CredentialStore {
  const dbName = options.dbName ?? "vauxr-browser-v1";
  const storeName = options.storeName ?? "identity";
  const recordKey = options.key ?? "current";

  function openDatabase(): Promise<IDBDatabase> {
    const idb = options.indexedDB ?? globalThis.indexedDB;
    if (!idb) {
      return Promise.reject(new Error("Browser credential storage unavailable."));
    }
    return new Promise<IDBDatabase>((resolve, reject) => {
      const request = idb.open(dbName, 1);
      request.onupgradeneeded = () => {
        request.result.createObjectStore(storeName);
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () =>
        reject(new Error("Browser credential storage unavailable."));
    });
  }

  async function get(): Promise<DeviceIdentity | undefined> {
    const db = await openDatabase();
    try {
      return await new Promise<DeviceIdentity | undefined>((resolve, reject) => {
        const request = db
          .transaction(storeName)
          .objectStore(storeName)
          .get(recordKey);
        request.onsuccess = () =>
          resolve(request.result as DeviceIdentity | undefined);
        request.onerror = () =>
          reject(new Error("Cannot read browser identity."));
      });
    } finally {
      db.close();
    }
  }

  async function set(identity: DeviceIdentity): Promise<void> {
    const db = await openDatabase();
    try {
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction(storeName, "readwrite", {
          durability: "strict",
        });
        tx.objectStore(storeName).put(identity, recordKey);
        tx.oncomplete = () => resolve();
        tx.onerror = tx.onabort = () =>
          reject(
            new Error(
              "Cannot durably save browser identity. Re-enrollment may be required.",
            ),
          );
      });
    } finally {
      db.close();
    }
    const saved = await get();
    if (
      saved?.token !== identity.token ||
      saved?.operationId !== identity.operationId ||
      saved?.deviceId !== identity.deviceId
    ) {
      throw new Error("Browser credential readback failed.");
    }
  }

  async function clear(): Promise<void> {
    const db = await openDatabase();
    try {
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction(storeName, "readwrite", {
          durability: "strict",
        });
        tx.objectStore(storeName).delete(recordKey);
        tx.oncomplete = () => resolve();
        tx.onerror = tx.onabort = () =>
          reject(new Error("Cannot clear browser identity."));
      });
    } finally {
      db.close();
    }
  }

  return { get, set, clear };
}
