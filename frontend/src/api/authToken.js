// Shared in-memory access token store.
// Keep this axios-free so fetch helpers imported by the Node worker stay light.

export const AUTH_EXPIRED_EVENT = 'km:auth-expired';

let _accessToken = null;

export function getAccessToken() {
  return _accessToken;
}

export function setAccessToken(token) {
  _accessToken = token || null;
}

export function clearAccessToken() {
  _accessToken = null;
}
