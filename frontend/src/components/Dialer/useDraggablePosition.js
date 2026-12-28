import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

const VIEWPORT_MARGIN = 8;
const DRAG_THRESHOLD = 5;

const clamp = (value, min, max) => {
  if (max < min) return min;
  return Math.min(Math.max(value, min), max);
};

const readStoredPosition = (storageKey) => {
  if (!storageKey) return null;
  try {
    const raw = window.localStorage.getItem(storageKey);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && Number.isFinite(parsed.left) && Number.isFinite(parsed.top)) {
      return { left: parsed.left, top: parsed.top };
    }
  } catch {
    // Ignore unreadable / corrupted stored positions.
  }
  return null;
};

const persistPosition = (storageKey, position) => {
  if (!storageKey || !position) return;
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(position));
  } catch {
    // Storage can be unavailable (private mode / quota); dragging still works.
  }
};

/**
 * Makes a fixed floating widget draggable anywhere inside the viewport.
 *
 * - The widget keeps its CSS default docking until the user actually drags it.
 * - Once moved, the position is stored in localStorage and clamped so the widget
 *   can never be lost off-screen (also after window resizes / layout changes).
 * - Clicks are suppressed only when the pointer moved past a drag threshold, so
 *   normal click-to-open / click-to-minimize behaviour keeps working.
 *
 * Usage:
 *   const { rootRef, rootStyle, rootClassName, handleProps, clickGuardProps } =
 *     useDraggablePosition('my_widget_position');
 *   <div ref={rootRef} style={rootStyle} className={`widget ${rootClassName}`} {...clickGuardProps}>
 *     <div className="widget-drag-handle" {...handleProps}>...</div>
 *   </div>
 */
export default function useDraggablePosition(storageKey, options = {}) {
  const { disabled = false, margin = VIEWPORT_MARGIN } = options;

  const rootRef = useRef(null);
  const dragSessionRef = useRef(null);
  const suppressClickRef = useRef(false);
  const suppressTimerRef = useRef(null);

  const [position, setPosition] = useState(() => readStoredPosition(storageKey));
  const [isDragging, setIsDragging] = useState(false);

  // Always keep the latest position available to event handlers without
  // re-binding listeners on every pointermove.
  const positionRef = useRef(position);
  positionRef.current = position;

  const applyPosition = useCallback((next) => {
    positionRef.current = next;
    setPosition(next);
  }, []);

  const handlePointerDown = useCallback(
    (event) => {
      if (disabled) return;
      if (event.pointerType === 'mouse' && event.button !== 0) return;

      const target = event.target;
      if (
        target &&
        typeof target.closest === 'function' &&
        target.closest('input, textarea, select, option, [data-drag-ignore="true"]')
      ) {
        return;
      }

      const root = rootRef.current;
      if (!root || dragSessionRef.current) return;

      if (suppressTimerRef.current) {
        window.clearTimeout(suppressTimerRef.current);
        suppressTimerRef.current = null;
      }
      suppressClickRef.current = false;

      const rect = root.getBoundingClientRect();
      const session = {
        pointerId: event.pointerId,
        captureTarget: event.currentTarget,
        startX: event.clientX,
        startY: event.clientY,
        startLeft: rect.left,
        startTop: rect.top,
        moved: false,
        onMove: null,
        onEnd: null
      };

      session.onMove = (moveEvent) => {
        if (moveEvent.pointerId !== session.pointerId) return;
        const dx = moveEvent.clientX - session.startX;
        const dy = moveEvent.clientY - session.startY;

        if (!session.moved) {
          if (Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
          session.moved = true;
          setIsDragging(true);
          // Capture only once a real drag starts so plain clicks on buttons
          // inside the drag handle still dispatch normally.
          try {
            session.captureTarget?.setPointerCapture?.(session.pointerId);
          } catch {
            // Pointer capture is optional; window listeners still track the drag.
          }
        }

        if (moveEvent.cancelable) moveEvent.preventDefault();

        const activeRoot = rootRef.current;
        const activeRect = activeRoot
          ? activeRoot.getBoundingClientRect()
          : { width: rect.width, height: rect.height };
        const maxLeft = window.innerWidth - activeRect.width - margin;
        const maxTop = window.innerHeight - activeRect.height - margin;

        applyPosition({
          left: clamp(session.startLeft + dx, margin, maxLeft),
          top: clamp(session.startTop + dy, margin, maxTop)
        });
      };

      session.onEnd = (endEvent) => {
        if (
          endEvent &&
          typeof endEvent.pointerId === 'number' &&
          endEvent.pointerId !== session.pointerId
        ) {
          return;
        }
        window.removeEventListener('pointermove', session.onMove);
        window.removeEventListener('pointerup', session.onEnd);
        window.removeEventListener('pointercancel', session.onEnd);
        dragSessionRef.current = null;

        if (!session.moved) return;

        setIsDragging(false);
        persistPosition(storageKey, positionRef.current);
        // Suppress the synthetic click that follows pointerup after a drag.
        suppressClickRef.current = true;
        suppressTimerRef.current = window.setTimeout(() => {
          suppressClickRef.current = false;
          suppressTimerRef.current = null;
        }, 150);
      };

      dragSessionRef.current = session;
      window.addEventListener('pointermove', session.onMove, { passive: false });
      window.addEventListener('pointerup', session.onEnd);
      window.addEventListener('pointercancel', session.onEnd);
    },
    [applyPosition, disabled, margin, storageKey]
  );

  const handleClickCapture = useCallback((event) => {
    if (!suppressClickRef.current) return;
    suppressClickRef.current = false;
    if (suppressTimerRef.current) {
      window.clearTimeout(suppressTimerRef.current);
      suppressTimerRef.current = null;
    }
    event.preventDefault();
    event.stopPropagation();
  }, []);

  // Remove any in-flight drag listeners if the component unmounts mid-drag.
  useEffect(
    () => () => {
      const session = dragSessionRef.current;
      if (session) {
        window.removeEventListener('pointermove', session.onMove);
        window.removeEventListener('pointerup', session.onEnd);
        window.removeEventListener('pointercancel', session.onEnd);
        dragSessionRef.current = null;
      }
      if (suppressTimerRef.current) {
        window.clearTimeout(suppressTimerRef.current);
        suppressTimerRef.current = null;
      }
    },
    []
  );

  const hasPosition = position !== null;

  // Keep a previously dragged widget inside the viewport when the window
  // resizes or the widget changes size (minimized pill <-> expanded window).
  useEffect(() => {
    if (!hasPosition || disabled) return undefined;

    const reclamp = () => {
      const root = rootRef.current;
      const current = positionRef.current;
      if (!root || !current) return;

      const rect = root.getBoundingClientRect();
      const maxLeft = window.innerWidth - rect.width - margin;
      const maxTop = window.innerHeight - rect.height - margin;
      const next = {
        left: clamp(current.left, margin, maxLeft),
        top: clamp(current.top, margin, maxTop)
      };
      if (next.left === current.left && next.top === current.top) return;

      applyPosition(next);
      persistPosition(storageKey, next);
    };

    reclamp();
    window.addEventListener('resize', reclamp);

    let observer = null;
    if (typeof ResizeObserver !== 'undefined' && rootRef.current) {
      observer = new ResizeObserver(reclamp);
      observer.observe(rootRef.current);
    }

    return () => {
      window.removeEventListener('resize', reclamp);
      if (observer) observer.disconnect();
    };
  }, [applyPosition, disabled, hasPosition, margin, storageKey]);

  const rootStyle = useMemo(
    () =>
      position
        ? {
            left: `${position.left}px`,
            top: `${position.top}px`,
            right: 'auto',
            bottom: 'auto'
          }
        : undefined,
    [position]
  );

  const handleProps = useMemo(
    () => ({
      onPointerDown: handlePointerDown,
      onDragStart: (event) => event.preventDefault()
    }),
    [handlePointerDown]
  );

  const clickGuardProps = useMemo(
    () => ({ onClickCapture: handleClickCapture }),
    [handleClickCapture]
  );

  return {
    rootRef,
    rootStyle,
    rootClassName: isDragging ? 'is-dragging' : '',
    isDragging,
    isPositioned: hasPosition,
    handleProps,
    clickGuardProps
  };
}
