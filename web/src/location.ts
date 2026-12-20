// The query of the address of a page. The shell routes by the path alone (App.tsx, usePath); a page that takes a value
// from the query (a board opened at an element by a hit of the search: /draw/b/<id>?element=<id>) reads it here. Every
// navigation of the shell sends LOCATION_EVENT, also one to the same path with another query, and so does the way back
// and forward of the browser (popstate): the value follows both.
import { useEffect, useState } from "react";

/** The event of the window after every navigation of the shell. */
export const LOCATION_EVENT = "manypens:location";

/** A value of the query of the address, and the number of navigations since the page opened (so that a page can tell
 * the same value asked for again, such as the same hit chosen twice). Null without the value. */
export function useQueryParam(name: string): { value: string | null; at: number } {
  const read = (at: number) => ({ value: new URLSearchParams(window.location.search).get(name), at });
  const [found, setFound] = useState(() => read(0));
  useEffect(() => {
    const update = () => setFound((before) => read(before.at + 1));
    window.addEventListener(LOCATION_EVENT, update);
    window.addEventListener("popstate", update);
    return () => {
      window.removeEventListener(LOCATION_EVENT, update);
      window.removeEventListener("popstate", update);
    };
  }, [name]);
  return found;
}
