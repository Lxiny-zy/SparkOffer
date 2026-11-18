/**
 * Shared pointer singleton — single source of truth for viewport cursor coordinates.
 *
 * Written by PointerFX.tsx (rAF-throttled) and read by canvas layers
 * (GeometricNetwork, ParticleField) without attaching duplicate window listeners.
 */
export const pointer = { x: -9999, y: -9999, active: false };
