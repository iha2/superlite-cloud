/** Link to a repo's page. The url (the stored, canonical form) tells apart one owner/name on two hosts. */
export const repoHref = (name: string, url?: string) =>
  `/repos/${name.includes("://") ? encodeURIComponent(name) : name.split("/").map(encodeURIComponent).join("/")}${url ? `?url=${encodeURIComponent(url)}` : ""}`;
