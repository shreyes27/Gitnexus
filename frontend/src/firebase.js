import { getApp, getApps, initializeApp } from "@firebase/app";
import {
  GithubAuthProvider,
  getAuth,
  indexedDBLocalPersistence,
  linkWithPopup,
  onAuthStateChanged,
  reauthenticateWithPopup,
  setPersistence,
  signInWithPopup,
  signOut,
} from "@firebase/auth";

const env = import.meta.env;
const firebaseConfig = {
  apiKey: env.VITE_FIREBASE_API_KEY,
  authDomain: env.VITE_FIREBASE_AUTH_DOMAIN,
  projectId: env.VITE_FIREBASE_PROJECT_ID,
  appId: env.VITE_FIREBASE_APP_ID,
};

export const firebaseConfigured = Object.values(firebaseConfig).every(
  (value) => typeof value === "string" && value.trim().length > 0,
);

const app = firebaseConfigured
  ? getApps().length > 0
    ? getApp()
    : initializeApp(firebaseConfig)
  : null;
export const auth = app ? getAuth(app) : null;

export function observeAuth(listener, onError) {
  if (!auth) return () => {};
  let unsubscribe = () => {};
  let active = true;
  // Persist Firebase Auth state only; the separate GitHub OAuth token is never persisted here.
  setPersistence(auth, indexedDBLocalPersistence)
    .then(() => {
      if (active) {
        unsubscribe = onAuthStateChanged(auth, listener, () => {
          if (active) onError?.(new Error("auth_state_unavailable"));
        });
      }
    })
    .catch(() => {
      if (active) onError?.(new Error("auth_persistence_unavailable"));
    });
  return () => {
    active = false;
    unsubscribe();
  };
}

export async function connectGitHub(currentUser) {
  if (!auth) throw new Error("firebase_not_configured");
  const provider = new GithubAuthProvider();
  // read:user is the narrow OAuth scope available through Firebase's GitHub provider.
  // It permits public repository reads, not private repository access or writes.
  provider.addScope("read:user");

  let result;
  if (!currentUser) {
    result = await signInWithPopup(auth, provider);
  } else {
    const linked = currentUser.providerData?.some(
      (item) => item.providerId === "github.com",
    );
    result = linked
      ? await reauthenticateWithPopup(currentUser, provider)
      : await linkWithPopup(currentUser, provider);
  }

  const credential = GithubAuthProvider.credentialFromResult(result);
  if (!credential?.accessToken) throw new Error("github_authorization_unavailable");
  return {
    user: result.user,
    accessToken: credential.accessToken,
    login: result.user.providerData?.find((item) => item.providerId === "github.com")?.displayName ?? null,
  };
}

export async function disconnect() {
  if (auth) await signOut(auth);
}

export function safeAuthErrorCode(error) {
  const code = typeof error?.code === "string" ? error.code : "";
  if (code === "auth/popup-closed-by-user" || code === "auth/cancelled-popup-request") {
    return "sign_in_cancelled";
  }
  if (code === "auth/operation-not-allowed") return "github_provider_not_enabled";
  if (code === "auth/unauthorized-domain") return "authorized_domain_required";
  if (code === "auth/account-exists-with-different-credential") return "account_link_required";
  return "authentication_failed";
}
