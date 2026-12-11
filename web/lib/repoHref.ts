export const repoHref = (name: string) => `/repos/${name.split("/").map(encodeURIComponent).join("/")}`;
