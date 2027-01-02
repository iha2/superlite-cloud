import { useCallback, useRef } from "react";

/** Runs actions one after the other, in the order they were asked for: a slow save can then never undo a later removal. */
export function useSerial() {
  const last = useRef<Promise<unknown>>(Promise.resolve());
  return useCallback(<T,>(action: () => Promise<T>): Promise<T> => {
    const next = last.current.then(action);
    last.current = next.catch(() => {});
    return next;
  }, []);
}
