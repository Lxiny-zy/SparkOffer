import { lazy, Suspense, ReactNode, useState, useEffect, useCallback } from "react";
import { BrowserRouter, Routes, Route, Navigate, useNavigate, useLocation } from "react-router-dom";
import { useRef } from "react";
import { Loader2, AlertTriangle, Cpu } from "lucide-react";
import * as Dialog from "@radix-ui/react-dialog";
import { Toaster } from "sonner";
import { AuthProvider, useAuth } from "./contexts/AuthContext";
import { onSessionExpired, resetSessionExpired } from "./api/client";
import Sidebar from "./components/Sidebar";
import FloatingAssistant from "./components/FloatingAssistant";
import ErrorBoundary from "./components/ErrorBoundary";
import PointerFX from "./components/PointerFX";
import Landing from "./pages/Landing";
import Login from "./pages/Login";
import Welcome from "./pages/Welcome";
import "./workspace.css";

// Lazy-loaded pages — only fetched when the route is visited
const Home = lazy(() => import("./pages/Home"));
const Interview = lazy(() => import("./pages/Interview"));
const Training = lazy(() => import("./pages/Training"));
const Review = lazy(() => import("./pages/Review"));
const History = lazy(() => import("./pages/History"));
const Profile = lazy(() => import("./pages/Profile"));
const TopicDetail = lazy(() => import("./pages/TopicDetail"));
const Knowledge = lazy(() => import("./pages/Knowledge"));
const KnowledgeTraining = lazy(() => import("./pages/KnowledgeTraining"));
const Graph = lazy(() => import("./pages/Graph"));
const JobPrep = lazy(() => import("./pages/JobTargets"));
const Favorites = lazy(() => import("./pages/Favorites"));
const AlgorithmSolver = lazy(() => import("./pages/AlgorithmSolver"));
const AlgorithmCollection = lazy(() => import("./pages/AlgorithmCollection"));
const Settings = lazy(() => import("./pages/Settings"));
const QAArena = lazy(() => import("./pages/QAArena"));
const RAGDashboard = lazy(() => import("./pages/RAGDashboard"));
const Diagnostics = lazy(() => import("./pages/Diagnostics"));
const NotFound = lazy(() => import("./pages/NotFound"));

function AppBootScreen() {
  return (
    <div className="sig-root min-h-screen flex items-center justify-center">
      <div className="flex flex-col items-center gap-3 text-[color:var(--sig-dim)]">
        <Loader2 className="w-6 h-6 animate-spin" style={{ color: "var(--sig-accent)" }} />
        <p className="sig-kicker">正在恢复会话…</p>
      </div>
    </div>
  );
}

function ProtectedRoute({ children }: { children: ReactNode }) {
  const { token, loading } = useAuth();
  if (loading) return <AppBootScreen />;
  if (!token) return <Navigate to="/" replace />;
  return children;
}

function PublicHome() {
  const { token, loading } = useAuth();
  if (loading) return <AppBootScreen />;
  if (token)
    return (
      <AppShell>
        <Welcome />
      </AppShell>
    );
  return <Landing />;
}

function AuthPage() {
  const { token, loading } = useAuth();
  if (loading) return <AppBootScreen />;
  if (token) return <Navigate to="/" replace />;
  return <Login />;
}

function AppShell({ children }: { children: ReactNode }) {
  const location = useLocation();
  const mainRef = useRef<HTMLElement>(null);
  const routeLabel = (() => {
    const path = location.pathname;
    if (path === "/") return "BASE / HOME";
    if (path.startsWith("/interview/")) return "SESSION / INTERVIEW";
    if (path.startsWith("/review/")) return "SESSION / REVIEW";
    if (path.startsWith("/profile/topic/")) return "PROFILE / TOPIC";
    const labels: Record<string, string> = {
      "/workspace": "TRAIN / DASHBOARD",
      "/history": "DATA / HISTORY",
      "/profile": "DATA / PROFILE",
      "/knowledge": "SYSTEM / KNOWLEDGE",
      "/knowledge-training": "TRAIN / KNOWLEDGE",
      "/graph": "DATA / GRAPH",
      "/job-prep": "TRAIN / JOB PREP",
      "/training": "TRAIN / WORKSPACE",
      "/favorites": "DATA / FAVORITES",
      "/algorithm": "TRAIN / ALGORITHM",
      "/algorithm/collection": "DATA / COLLECTION",
      "/settings": "SYSTEM / SETTINGS",
      "/qa-arena": "TRAIN / Q&A ARENA",
      "/rag-dashboard": "SYSTEM / RAG QUALITY",
    };
    return labels[path] || "SYSTEM / WORKSPACE";
  })();

  // Move the reading cursor to the new page after navigation. This gives
  // keyboard and screen-reader users a deterministic starting point instead
  // of leaving focus on the control that triggered the previous route.
  useEffect(() => {
    document.title = `${routeLabel} | SparkOffer`;
    const timer = window.setTimeout(() => {
      mainRef.current?.focus({ preventScroll: true });
    }, 0);
    return () => window.clearTimeout(timer);
  }, [location.key, routeLabel]);

  return (
    // h-dvh (dynamic viewport height) tracks the mobile browser chrome expanding/
    // collapsing — plain 100vh clips the composer on mobile when the URL bar shows.
    <div className="sig-root sig-app-shell flex flex-col md:flex-row h-dvh">
      <Sidebar />
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[110] focus:px-3 focus:py-2 focus:bg-bg focus:text-text focus:border focus:border-primary"
      >
        Skip to main content
      </a>
      <main
        ref={mainRef}
        id="main-content"
        tabIndex={-1}
        aria-label={routeLabel}
        className="sig-app-main flex-1 overflow-hidden flex flex-col relative focus:outline-none"
      >
        <div className="sig-system-bar hidden md:flex shrink-0" aria-label="系统状态">
          <div className="flex items-center gap-2 min-w-0">
            <Cpu size={13} aria-hidden="true" />
            <span className="truncate">SPARKOFFER / ADAPTIVE INTERVIEW OS</span>
          </div>
          <div className="flex items-center gap-5 shrink-0">
            <span className="sig-system-route">{routeLabel}</span>
          </div>
        </div>
        {/* Sticky wrapper (height 0) keeps the static blueprint grid glued to the
            viewport while content scrolls — no parallax, no particle animation. */}
        <div className="hidden md:block sticky top-0 left-0 h-0 w-full z-0 pointer-events-none">
          <div className="absolute top-0 left-0 right-0 h-screen overflow-hidden">
            <div className="sig-grid absolute inset-0 opacity-70" />
          </div>
        </div>
        <div className="sig-app-content relative z-[1] flex-1 flex flex-col min-h-0">
          {/* Route transition: keying the wrapper on location.key remounts the
              page subtree each navigation, replaying the fade-in-up entrance.
              Pure CSS (GPU transform/opacity), zero-dependency, and the global
              reduced-motion media query flattens it for motion-averse users. */}
          <div key={location.key} className="sig-page-enter flex-1 flex flex-col min-h-0">
            <Suspense fallback={
              <div className="flex-1 flex items-center justify-center">
                <Loader2 className="w-6 h-6 animate-spin" style={{ color: "var(--sig-accent)" }} />
              </div>
            }>
              {children}
            </Suspense>
          </div>
        </div>
      </main>
      <FloatingAssistant />
    </div>
  );
}

function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<PublicHome />} />
      <Route path="/login" element={<AuthPage />} />
      <Route
        path="/*"
        element={
          <ProtectedRoute>
            <AppShell>
              <Routes>
                <Route path="/workspace" element={<Home />} />
                <Route path="/interview/:sessionId" element={<Interview />} />
                <Route path="/review/:sessionId" element={<Review />} />
                <Route path="/history" element={<History />} />
                <Route path="/profile" element={<Profile />} />
                <Route path="/profile/topic/:topic" element={<TopicDetail />} />
                <Route path="/knowledge" element={<Knowledge />} />
                <Route path="/knowledge-training" element={<KnowledgeTraining />} />
                <Route path="/graph" element={<Graph />} />
                <Route path="/job-prep" element={<JobPrep />} />
                <Route path="/training" element={<Training />} />
                <Route path="/favorites" element={<Favorites />} />
                <Route path="/algorithm" element={<AlgorithmSolver />} />
                <Route path="/algorithm/collection" element={<AlgorithmCollection />} />
                <Route path="/settings" element={<Settings />} />
                <Route path="/qa-arena" element={<QAArena />} />
                <Route path="/rag-dashboard" element={<RAGDashboard />} />
                <Route path="/diagnostics" element={<Diagnostics />} />
                <Route path="*" element={<NotFound />} />
              </Routes>
            </AppShell>
          </ProtectedRoute>
        }
      />
    </Routes>
  );
}

// Tracks the .dark class on <html> (toggled by Sidebar) so sonner toasts follow
// the active theme instead of always rendering light.
function useIsDark() {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains("dark"));
  useEffect(() => {
    const observer = new MutationObserver(() =>
      setDark(document.documentElement.classList.contains("dark"))
    );
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    return () => observer.disconnect();
  }, []);
  return dark;
}

function ThemedToaster() {
  const dark = useIsDark();
  return <Toaster position="top-right" richColors closeButton expand={false} duration={3500} theme={dark ? "dark" : "light"} />;
}

function SessionExpiredModal() {
  const [show, setShow] = useState(false);
  const { logout } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();

  useEffect(() => {
    return onSessionExpired(() => setShow(true));
  }, []);

  const handleReLogin = useCallback(() => {
    const returnTo = `${location.pathname}${location.search}${location.hash}`;
    setShow(false);
    resetSessionExpired();
    logout();
    navigate("/login", { replace: true, state: { returnTo } });
  }, [location.hash, location.pathname, location.search, logout, navigate]);

  if (!show) return null;

  return (
    <Dialog.Root open={show} onOpenChange={(next) => { if (next) setShow(true); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-[100]" style={{ background: "var(--sig-overlay)" }} />
        <Dialog.Content
          className="sig-root sig-card fixed left-1/2 top-1/2 z-[101] w-[calc(100%-2rem)] max-w-sm -translate-x-1/2 -translate-y-1/2 p-6 text-center animate-fade-in"
          onEscapeKeyDown={(event) => event.preventDefault()}
          onPointerDownOutside={(event) => event.preventDefault()}
        >
          <div className="space-y-4">
            <div className="w-12 h-12 rounded-full flex items-center justify-center mx-auto" style={{ background: "color-mix(in srgb, var(--sig-warning) 14%, transparent)" }}>
              <AlertTriangle className="w-6 h-6" style={{ color: "var(--sig-warning)" }} aria-hidden="true" />
            </div>
            <Dialog.Title className="text-lg font-semibold">登录已过期</Dialog.Title>
            <Dialog.Description className="text-sm text-[color:var(--sig-dim)]">
              你的登录状态已失效，请重新登录。登录后会回到当前页面，未保存的表单内容可能需要重新填写。
            </Dialog.Description>
            <button onClick={handleReLogin} className="sig-btn sig-btn-accent w-full justify-center">
              重新登录
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <ErrorBoundary>
          <PointerFX />
          <SessionExpiredModal />
          <AppRoutes />
          <ThemedToaster />
        </ErrorBoundary>
      </BrowserRouter>
    </AuthProvider>
  );
}

export default App;
