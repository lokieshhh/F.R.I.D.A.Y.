import * as THREE from "./node_modules/three/build/three.module.js";

const popupEl = document.getElementById("popup");
const badgeEl = document.getElementById("state-badge");
const statusEl = document.getElementById("status-text");
const canvas = document.getElementById("brain-canvas");

const STATE_LABELS = {
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
  idle: "Idle",
};

let activeState = "idle";
let externalVolume = null;
let smoothedLevel = 0;
let isAnimating = false;
let rafId = null;

// Mic volume is streamed directly from Python's sounddevice input so Electron never steals mic access.

// ---------------------------------------------------------------------------
// Three.js Glowing Neural Brain + Siri-Inspired Energy Shell
// ---------------------------------------------------------------------------
const renderer = new THREE.WebGLRenderer({
  canvas,
  alpha: true,
  antialias: true,
  powerPreference: "high-performance",
});
renderer.setClearColor(0x000000, 0);
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.setSize(240, 240, false);

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(40, 1, 0.1, 100);
camera.position.z = 4.25;

function createGlowTexture(innerRgba, midRgba) {
  const texCanvas = document.createElement("canvas");
  texCanvas.width = 64;
  texCanvas.height = 64;
  const ctx = texCanvas.getContext("2d");
  const grad = ctx.createRadialGradient(32, 32, 0, 32, 32, 32);
  grad.addColorStop(0.0, innerRgba);
  grad.addColorStop(0.32, midRgba);
  grad.addColorStop(1.0, "rgba(0, 0, 0, 0)");
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 64, 64);
  const texture = new THREE.CanvasTexture(texCanvas);
  texture.needsUpdate = true;
  return texture;
}

const nodeTexture = createGlowTexture("rgba(224, 247, 255, 1)", "rgba(56, 189, 248, 0.75)");
const dustTexture = createGlowTexture("rgba(125, 211, 252, 0.85)", "rgba(14, 165, 233, 0.3)");
const flareTexture = createGlowTexture("rgba(186, 230, 253, 0.72)", "rgba(14, 165, 233, 0.28)");

const orbGroup = new THREE.Group();
scene.add(orbGroup);

// 0) Dark translucent sapphire sphere interior (BackSide + renderOrder -1 so inner brain shines in front)
const innerGlass = new THREE.Mesh(
  new THREE.SphereGeometry(1.16, 48, 48),
  new THREE.MeshBasicMaterial({
    color: new THREE.Color("#030c1e"),
    side: THREE.BackSide,
    transparent: true,
    opacity: 0.9,
    depthWrite: false,
  })
);
innerGlass.renderOrder = -1;
orbGroup.add(innerGlass);

// 1) Translucent Siri-like outer Fresnel glass shell
const shellGeo = new THREE.SphereGeometry(1.18, 48, 48);
const shellMat = new THREE.ShaderMaterial({
  transparent: true,
  depthWrite: false,
  blending: THREE.AdditiveBlending,
  uniforms: {
    uColor: { value: new THREE.Color("#38bdf8") },
    uIntensity: { value: 0.95 },
  },
  vertexShader: `
    varying vec3 vNormal;
    varying vec3 vViewPos;
    void main() {
      vec4 mvPos = modelViewMatrix * vec4(position, 1.0);
      vNormal = normalize(normalMatrix * normal);
      vViewPos = -mvPos.xyz;
      gl_Position = projectionMatrix * mvPos;
    }
  `,
  fragmentShader: `
    uniform vec3 uColor;
    uniform float uIntensity;
    varying vec3 vNormal;
    varying vec3 vViewPos;
    void main() {
      float fresnel = pow(1.0 - max(0.0, dot(normalize(vNormal), normalize(vViewPos))), 3.2);
      gl_FragColor = vec4(uColor, fresnel * uIntensity);
    }
  `,
});
const glassShell = new THREE.Mesh(shellGeo, shellMat);
glassShell.renderOrder = 5;
orbGroup.add(glassShell);

// 2) Bright core flare (reference Siri orb center glow)
const coreFlare = new THREE.Sprite(
  new THREE.SpriteMaterial({
    map: flareTexture,
    color: new THREE.Color("#bae6fd"),
    transparent: true,
    opacity: 0.92,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  })
);
coreFlare.scale.set(1.65, 1.65, 1);
coreFlare.renderOrder = 1;
orbGroup.add(coreFlare);

// 3) Neural Brain Nodes (Fibonacci sphere shaped into dual cerebral hemispheres)
const NODE_COUNT = 88;
const nodeBasePositions = [];
const nodePositions = new Float32Array(NODE_COUNT * 3);
const nodeColors = new Float32Array(NODE_COUNT * 3);
const goldenAngle = Math.PI * (3 - Math.sqrt(5));

const cIce = new THREE.Color("#e0f2fe");
const cCyan = new THREE.Color("#38bdf8");
const cDeep = new THREE.Color("#0284c7");
const _tmpColor = new THREE.Color();

for (let i = 0; i < NODE_COUNT; i += 1) {
  const yNorm = 1 - (i / (NODE_COUNT - 1)) * 2;
  const radiusAtY = Math.sqrt(Math.max(0, 1 - yNorm * yNorm));
  const theta = goldenAngle * i;

  let x = Math.cos(theta) * radiusAtY;
  let y = yNorm;
  let z = Math.sin(theta) * radiusAtY;

  // Subtle brain-lobe silhouette: slight central fissure + elongated front-to-back axis
  const fissure = 1.0 - 0.14 * Math.exp(-Math.abs(x) * 6.5) * Math.max(0, y + 0.3);
  const r = (0.72 + 0.14 * Math.sin(i * 1.7)) * fissure;
  x *= r * 0.94;
  y *= r * 0.84;
  z *= r * 1.06;

  nodeBasePositions.push(new THREE.Vector3(x, y, z));
  nodePositions[i * 3] = x;
  nodePositions[i * 3 + 1] = y;
  nodePositions[i * 3 + 2] = z;

  const col = cCyan.clone().lerp(cIce, (i % 5) / 5);
  nodeColors[i * 3] = col.r;
  nodeColors[i * 3 + 1] = col.g;
  nodeColors[i * 3 + 2] = col.b;
}

const nodeGeo = new THREE.BufferGeometry();
nodeGeo.setAttribute("position", new THREE.BufferAttribute(nodePositions, 3));
nodeGeo.setAttribute("color", new THREE.BufferAttribute(nodeColors, 3));
const nodeMat = new THREE.PointsMaterial({
  size: 0.24,
  map: nodeTexture,
  vertexColors: true,
  transparent: true,
  opacity: 1.0,
  blending: THREE.AdditiveBlending,
  depthWrite: false,
});
const neuralNodes = new THREE.Points(nodeGeo, nodeMat);
neuralNodes.renderOrder = 3;
orbGroup.add(neuralNodes);

// 4) Synaptic Connections connecting nearby neural nodes
const edgePairs = [];
for (let i = 0; i < NODE_COUNT; i += 1) {
  for (let j = i + 1; j < NODE_COUNT; j += 1) {
    const dist = nodeBasePositions[i].distanceTo(nodeBasePositions[j]);
    if (dist < 0.48) {
      edgePairs.push([i, j]);
    }
  }
}

const edgePositions = new Float32Array(edgePairs.length * 6);
const edgeColors = new Float32Array(edgePairs.length * 6);
const edgeGeo = new THREE.BufferGeometry();
edgeGeo.setAttribute("position", new THREE.BufferAttribute(edgePositions, 3));
edgeGeo.setAttribute("color", new THREE.BufferAttribute(edgeColors, 3));
const edgeMat = new THREE.LineBasicMaterial({
  vertexColors: true,
  transparent: true,
  opacity: 0.85,
  blending: THREE.AdditiveBlending,
  depthWrite: false,
});
const synapses = new THREE.LineSegments(edgeGeo, edgeMat);
synapses.renderOrder = 2;
orbGroup.add(synapses);

// 5) Swirling Volumetric Particle Cloud
const DUST_COUNT = 260;
const dustAngles = new Float32Array(DUST_COUNT);
const dustRadii = new Float32Array(DUST_COUNT);
const dustTilt = new Float32Array(DUST_COUNT);
const dustPositions = new Float32Array(DUST_COUNT * 3);

for (let i = 0; i < DUST_COUNT; i += 1) {
  dustAngles[i] = Math.random() * Math.PI * 2;
  dustRadii[i] = 0.42 + Math.random() * 0.68;
  dustTilt[i] = (Math.random() - 0.5) * Math.PI;
}

const dustGeo = new THREE.BufferGeometry();
dustGeo.setAttribute("position", new THREE.BufferAttribute(dustPositions, 3));
const dustMat = new THREE.PointsMaterial({
  size: 0.065,
  map: dustTexture,
  color: new THREE.Color("#7dd3fc"),
  transparent: true,
  opacity: 0.72,
  blending: THREE.AdditiveBlending,
  depthWrite: false,
});
const dustCloud = new THREE.Points(dustGeo, dustMat);
orbGroup.add(dustCloud);

// 6) Translucent Siri-inspired Additive Energy Ribbons/Petals inside the shell
const ribbons = [];
const ribbonConfigs = [
  { color: "#38bdf8", rx: 0.55, ry: 0.25, rz: 0.85, speed: 0.9 },
  { color: "#0ea5e9", rx: -0.78, ry: 0.48, rz: -0.35, speed: -0.75 },
  { color: "#22d3ee", rx: 0.28, ry: -0.88, rz: 0.48, speed: 0.6 },
  { color: "#bae6fd", rx: -0.32, ry: -0.45, rz: 1.15, speed: -0.5 },
];

for (const cfg of ribbonConfigs) {
  const shape = new THREE.Shape();
  shape.absellipse(0, 0, 0.94, 0.42, 0, Math.PI * 2, false, 0);
  const geo = new THREE.ShapeGeometry(shape, 48);
  const mat = new THREE.MeshBasicMaterial({
    color: new THREE.Color(cfg.color),
    side: THREE.DoubleSide,
    transparent: true,
    opacity: 0.2,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  });
  const petal = new THREE.Mesh(geo, mat);
  petal.rotation.set(cfg.rx, cfg.ry, cfg.rz);
  petal.renderOrder = 1;
  orbGroup.add(petal);
  ribbons.push({ line: petal, speed: cfg.speed });
}

// 7) Speaking Ripple Rings (radiate outward when state === 'speaking')
const rippleRings = [];
for (let i = 0; i < 2; i += 1) {
  const rGeo = new THREE.RingGeometry(0.96, 1.0, 64);
  const rMat = new THREE.MeshBasicMaterial({
    color: new THREE.Color("#7dd3fc"),
    side: THREE.DoubleSide,
    transparent: true,
    opacity: 0,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  });
  const ring = new THREE.Mesh(rGeo, rMat);
  orbGroup.add(ring);
  rippleRings.push(ring);
}

// ---------------------------------------------------------------------------
// Render & State Animation Loop
// ---------------------------------------------------------------------------
const clock = new THREE.Clock();

function renderFrame() {
  if (!isAnimating) return;
  rafId = requestAnimationFrame(renderFrame);

  const dt = Math.min(0.05, clock.getDelta());
  const t = clock.elapsedTime;

  // Target reactivity level per state
  let targetLevel = 0.15;
  if (activeState === "listening") {
    targetLevel = externalVolume !== null
      ? Math.max(0.14, externalVolume)
      : 0.22 + 0.12 * Math.abs(Math.sin(t * 3.8));
  } else if (activeState === "thinking") {
    targetLevel = 0.32 + 0.12 * Math.sin(t * 2.2);
  } else if (activeState === "speaking") {
    const speechEnvelope = externalVolume !== null
      ? externalVolume
      : 0.45 + 0.35 * Math.abs(Math.sin(t * 7.5)) * Math.abs(Math.cos(t * 3.1));
    targetLevel = speechEnvelope;
  }

  smoothedLevel += (targetLevel - smoothedLevel) * Math.min(1, dt * 11);

  // Rotation dynamics
  const swirlSpeed = activeState === "thinking" ? 0.85 : activeState === "speaking" ? 0.45 : 0.25;
  orbGroup.rotation.y += dt * swirlSpeed;
  orbGroup.rotation.x = Math.sin(t * 0.5) * 0.14;

  // Overall breathing scale
  const scalePulse =
    activeState === "listening"
      ? 0.96 + smoothedLevel * 0.26
      : activeState === "speaking"
      ? 1.0 + smoothedLevel * 0.12
      : 0.98 + Math.sin(t * 1.8) * 0.03;
  orbGroup.scale.setScalar(scalePulse);

  // Update neural nodes + ripple distortion
  const posArr = nodeGeo.attributes.position.array;
  const colArr = nodeGeo.attributes.color.array;
  for (let i = 0; i < NODE_COUNT; i += 1) {
    const base = nodeBasePositions[i];
    let radialBoost = 1.0;

    if (activeState === "listening") {
      radialBoost = 1.0 + smoothedLevel * 0.16 * Math.sin(t * 5.0 + i * 0.4);
    } else if (activeState === "thinking") {
      radialBoost = 1.0 + 0.05 * Math.sin(t * 2.4 + base.y * 4.0);
    } else if (activeState === "speaking") {
      const ripple = Math.sin(base.length() * 8.0 - t * 9.0);
      radialBoost = 1.0 + 0.09 * smoothedLevel * ripple;
    }

    posArr[i * 3] = base.x * radialBoost;
    posArr[i * 3 + 1] = base.y * radialBoost;
    posArr[i * 3 + 2] = base.z * radialBoost;

    const pulseWave =
      activeState === "thinking"
        ? 0.5 + 0.5 * Math.sin(t * 3.5 - base.y * 3.5 + base.x * 2.0)
        : 0.45 + 0.55 * smoothedLevel;
    _tmpColor.copy(cDeep).lerp(cIce, pulseWave);
    colArr[i * 3] = _tmpColor.r;
    colArr[i * 3 + 1] = _tmpColor.g;
    colArr[i * 3 + 2] = _tmpColor.b;
  }
  nodeGeo.attributes.position.needsUpdate = true;
  nodeGeo.attributes.color.needsUpdate = true;

  // Sync synaptic edge endpoints and shimmer colors
  const ePos = edgeGeo.attributes.position.array;
  const eCol = edgeGeo.attributes.color.array;
  for (let k = 0; k < edgePairs.length; k += 1) {
    const [a, b] = edgePairs[k];
    const ax = posArr[a * 3], ay = posArr[a * 3 + 1], az = posArr[a * 3 + 2];
    const bx = posArr[b * 3], by = posArr[b * 3 + 1], bz = posArr[b * 3 + 2];
    ePos[k * 6] = ax; ePos[k * 6 + 1] = ay; ePos[k * 6 + 2] = az;
    ePos[k * 6 + 3] = bx; ePos[k * 6 + 4] = by; ePos[k * 6 + 5] = bz;

    const glow = 0.55 + 0.65 * (0.5 + 0.5 * Math.sin(t * 3.0 + k * 0.25)) * (0.65 + smoothedLevel);
    eCol[k * 6] = 0.35 * glow; eCol[k * 6 + 1] = 0.85 * glow; eCol[k * 6 + 2] = 1.0 * glow;
    eCol[k * 6 + 3] = 0.65 * glow; eCol[k * 6 + 4] = 0.94 * glow; eCol[k * 6 + 5] = 1.0 * glow;
  }
  edgeGeo.attributes.position.needsUpdate = true;
  edgeGeo.attributes.color.needsUpdate = true;

  // Swirl volumetric dust particles
  const dArr = dustGeo.attributes.position.array;
  const orbitRate = activeState === "thinking" ? 1.15 : 0.45;
  for (let i = 0; i < DUST_COUNT; i += 1) {
    dustAngles[i] += dt * orbitRate * (0.6 + (i % 5) * 0.14);
    const a = dustAngles[i];
    const r = dustRadii[i] * (activeState === "listening" ? 0.95 + smoothedLevel * 0.2 : 1.0);
    const tilt = dustTilt[i] + Math.sin(t * 0.7 + i) * 0.12;
    dArr[i * 3] = Math.cos(a) * Math.cos(tilt) * r;
    dArr[i * 3 + 1] = Math.sin(tilt) * r;
    dArr[i * 3 + 2] = Math.sin(a) * Math.cos(tilt) * r;
  }
  dustGeo.attributes.position.needsUpdate = true;

  // Rotate Siri-style energy petals
  for (const r of ribbons) {
    r.line.rotation.z += dt * r.speed * (activeState === "thinking" ? 1.8 : 1.0);
    r.line.rotation.x += dt * r.speed * 0.45;
    r.line.material.opacity = 0.24 + smoothedLevel * 0.26;
  }

  // Speaking ripple rings
  for (let i = 0; i < rippleRings.length; i += 1) {
    const ring = rippleRings[i];
    if (activeState === "speaking") {
      const phase = ((t * 1.15 + i * 0.5) % 1.0);
      const s = 0.85 + phase * 0.72;
      ring.scale.setScalar(s);
      ring.lookAt(camera.position);
      ring.material.opacity = (1.0 - phase) * (0.45 + smoothedLevel * 0.35);
    } else {
      ring.material.opacity = 0;
    }
  }

  // Core flare & Fresnel glass rim intensity
  const flareScale = 1.45 + smoothedLevel * 0.75;
  coreFlare.scale.set(flareScale, flareScale, 1);
  coreFlare.material.opacity = 0.5 + smoothedLevel * 0.42;
  shellMat.uniforms.uIntensity.value = 0.55 + smoothedLevel * 0.45;

  renderer.render(scene, camera);
}

function startRenderLoop() {
  if (isAnimating) return;
  isAnimating = true;
  clock.getDelta();
  renderFrame();
}

function stopRenderLoop() {
  isAnimating = false;
  if (rafId !== null) {
    cancelAnimationFrame(rafId);
    rafId = null;
  }
}

// ---------------------------------------------------------------------------
// IPC State Handling from Electron Main Process
// ---------------------------------------------------------------------------
function applyStatePayload(payload) {
  const nextState = payload?.state || "idle";
  activeState = nextState;
  externalVolume = typeof payload?.volume === "number" ? Math.max(0, Math.min(1, payload.volume)) : null;

  popupEl.dataset.state = nextState;
  const label = STATE_LABELS[nextState] || "FRIDAY";
  badgeEl.textContent = `FRIDAY · ${label}`;
  if (typeof payload?.text === "string" && payload.text.length > 0) {
    statusEl.textContent = payload.text;
  } else if (!payload?.keepText && nextState !== "idle") {
    statusEl.textContent = label;
  }

  if (nextState === "idle" || payload?.visible === false) {
    popupEl.classList.remove("visible");
    setTimeout(() => {
      if (activeState === "idle") stopRenderLoop();
    }, 260);
    return;
  }

  startRenderLoop();
  requestAnimationFrame(() => {
    popupEl.classList.add("visible");
  });
}

if (window.fridayUI) {
  window.fridayUI.onState(applyStatePayload);
  window.fridayUI.notifyReady();
}
