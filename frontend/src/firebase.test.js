import { beforeEach, describe, expect, it, vi } from "vitest";

const firebaseMocks = vi.hoisted(() => ({
  app: {},
  auth: {},
  setPersistence: vi.fn(),
  onAuthStateChanged: vi.fn(),
  signInWithPopup: vi.fn(),
  reauthenticateWithPopup: vi.fn(),
  linkWithPopup: vi.fn(),
  providerInstances: [],
  getApps: vi.fn(() => []),
  getApp: vi.fn(),
  initializeApp: vi.fn(() => firebaseMocks.app),
  getAuth: vi.fn(() => firebaseMocks.auth),
  indexedDBLocalPersistence: { name: "indexeddb-local" },
}));

vi.mock("@firebase/app", () => ({
  getApp: firebaseMocks.getApp,
  getApps: firebaseMocks.getApps,
  initializeApp: firebaseMocks.initializeApp,
}));

vi.mock("@firebase/auth", () => ({
  GithubAuthProvider: class {
    constructor() { this.scopes = []; firebaseMocks.providerInstances.push(this); }
    addScope(scope) { this.scopes.push(scope); }
    static credentialFromResult(result) { return result.credential; }
  },
  getAuth: firebaseMocks.getAuth,
  indexedDBLocalPersistence: firebaseMocks.indexedDBLocalPersistence,
  linkWithPopup: firebaseMocks.linkWithPopup,
  onAuthStateChanged: firebaseMocks.onAuthStateChanged,
  reauthenticateWithPopup: firebaseMocks.reauthenticateWithPopup,
  setPersistence: firebaseMocks.setPersistence,
  signInWithPopup: firebaseMocks.signInWithPopup,
  signOut: vi.fn(),
}));

describe("Firebase Auth persistence initialization", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("VITE_FIREBASE_API_KEY", "test-web-api-key");
    vi.stubEnv("VITE_FIREBASE_AUTH_DOMAIN", "test.example.invalid");
    vi.stubEnv("VITE_FIREBASE_PROJECT_ID", "test-project");
    vi.stubEnv("VITE_FIREBASE_APP_ID", "test-app-id");
    firebaseMocks.setPersistence.mockReset();
    firebaseMocks.onAuthStateChanged.mockReset();
    firebaseMocks.signInWithPopup.mockReset();
    firebaseMocks.reauthenticateWithPopup.mockReset();
    firebaseMocks.linkWithPopup.mockReset();
    firebaseMocks.providerInstances.length = 0;
  });

  it("uses Firebase IndexedDB persistence before observing auth state", async () => {
    firebaseMocks.setPersistence.mockResolvedValue(undefined);
    firebaseMocks.onAuthStateChanged.mockReturnValue(() => {});
    const { observeAuth } = await import("./firebase.js");
    const listener = vi.fn();
    const stop = observeAuth(listener);

    await vi.waitFor(() => expect(firebaseMocks.onAuthStateChanged).toHaveBeenCalled());
    expect(firebaseMocks.initializeApp).toHaveBeenCalledWith(expect.objectContaining({
      projectId: "test-project",
      authDomain: "test.example.invalid",
      appId: "test-app-id",
    }));
    expect(firebaseMocks.setPersistence).toHaveBeenCalledWith(
      firebaseMocks.auth,
      firebaseMocks.indexedDBLocalPersistence,
    );
    expect(firebaseMocks.onAuthStateChanged).toHaveBeenCalledWith(firebaseMocks.auth, listener, expect.any(Function));
    stop();
  });

  it("reports persistence initialization failure without exposing SDK details", async () => {
    firebaseMocks.setPersistence.mockRejectedValue(new Error("sensitive SDK diagnostics"));
    const { observeAuth } = await import("./firebase.js");
    const onError = vi.fn();
    observeAuth(vi.fn(), onError);

    await vi.waitFor(() => expect(onError).toHaveBeenCalled());
    expect(onError.mock.calls[0][0].message).toBe("auth_persistence_unavailable");
    expect(onError.mock.calls[0][0].message).not.toContain("sensitive SDK diagnostics");
    expect(firebaseMocks.onAuthStateChanged).not.toHaveBeenCalled();
  });

  it("starts a fresh GitHub sign-in and returns only the newly issued OAuth credential", async () => {
    const result = { user: { providerData: [] }, credential: { accessToken: "fresh-github-token" } };
    firebaseMocks.signInWithPopup.mockResolvedValue(result);
    const { connectGitHub } = await import("./firebase.js");

    const connected = await connectGitHub(null);

    expect(firebaseMocks.signInWithPopup).toHaveBeenCalledWith(firebaseMocks.auth, expect.any(Object));
    expect(firebaseMocks.reauthenticateWithPopup).not.toHaveBeenCalled();
    expect(firebaseMocks.providerInstances[0].scopes).toEqual(["read:user"]);
    expect(connected).toEqual({ user: result.user, accessToken: "fresh-github-token", login: null });
  });

  it("reauthenticates an existing linked GitHub user to obtain a fresh OAuth credential", async () => {
    const currentUser = { providerData: [{ providerId: "github.com" }] };
    const result = { user: currentUser, credential: { accessToken: "renewed-github-token" } };
    firebaseMocks.reauthenticateWithPopup.mockResolvedValue(result);
    const { connectGitHub } = await import("./firebase.js");

    const connected = await connectGitHub(currentUser);

    expect(firebaseMocks.reauthenticateWithPopup).toHaveBeenCalledWith(currentUser, expect.any(Object));
    expect(firebaseMocks.signInWithPopup).not.toHaveBeenCalled();
    expect(connected.accessToken).toBe("renewed-github-token");
  });
});
