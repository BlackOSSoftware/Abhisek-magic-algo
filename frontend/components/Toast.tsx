"use client";

import { useEffect, useRef } from "react";

export function Toast({ message, onClose }: { message: string | null; onClose: () => void }) {
  // Keep latest onClose without re-arming the timer on every parent re-render
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!message) return;
    const t = setTimeout(() => onCloseRef.current(), 3200);
    return () => clearTimeout(t);
  }, [message]);
  if (!message) return null;
  return (
    <div className="fixed bottom-20 md:bottom-4 right-4 z-50 bg-panel border border-border shadow-lg px-4 py-2 rounded text-sm">
      {message}
    </div>
  );
}
