import { defineConfig } from "astro/config";
import starlight from "@astrojs/starlight";
import mermaid from "astro-mermaid";

export default defineConfig({
  site: "https://iha2.github.io",
  base: "/superlite-cloud",
  integrations: [
    mermaid({ theme: "default", autoTheme: true }),
    starlight({
      title: "superlite cloud",
      logo: { src: "./src/assets/logo.svg" },
      social: [
        { icon: "github", label: "GitHub", href: "https://github.com/iha2/superlite-cloud" },
      ],
      editLink: { baseUrl: "https://github.com/iha2/superlite-cloud/edit/site/" },
      lastUpdated: true,
      customCss: ["./src/styles/custom.css"],
      sidebar: [
        { label: "Getting started", items: [{ autogenerate: { directory: "start" } }] },
        { label: "Using it", items: [{ autogenerate: { directory: "use" } }] },
        { label: "How a run works", items: [{ autogenerate: { directory: "run" } }] },
        { label: "Running the server", items: [{ autogenerate: { directory: "server" } }] },
        { label: "Reference", items: [{ autogenerate: { directory: "reference" } }] },
      ],
    }),
  ],
});
