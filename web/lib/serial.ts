import { useCallback, useRef } from "react";

export type Serial = <T>(action: () => Promise<T>) => Promise<T>;

/** Runs actions one after the other, in the order they were asked for: a slow save can then never undo a later
 *  removal. There is no time limit: an action let go while its request may still arrive would lose that order. */
export function useSerial(): Serial {
  const last = useRef<Promise<unknown>>(Promise.resolve());
  return useCallback(<T,>(action: () => Promise<T>): Promise<T> => {
    const next = last.current.then(action);
    last.current = next.catch(() => {});
    return next;
  }, []);
}
