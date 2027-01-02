import { useCallback, useRef } from "react";

/** How long one action may hold back the next: well over the server's token test, short of a dead connection. */
export const MAX_WAIT_MS = 45_000;

const settled = (p: Promise<unknown>) =>
  new Promise<void>((done) => {
    const timer = setTimeout(done, MAX_WAIT_MS);
    const end = () => {
      clearTimeout(timer);
      done();
    };
    p.then(end, end);
  });

/** Runs actions one after the other, in the order they were asked for: a slow save can then never undo a later removal. */
export function useSerial() {
  const last = useRef<Promise<unknown>>(Promise.resolve());
  return useCallback(<T,>(action: () => Promise<T>): Promise<T> => {
    const next = last.current.then(action);
    // Counted from when the action starts, not from when it was asked for.
    last.current = last.current.then(() => settled(next));
    return next;
  }, []);
}
