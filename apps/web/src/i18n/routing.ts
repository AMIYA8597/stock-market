import { defineRouting } from "next-intl/routing";

export const routing = defineRouting({
  // Restrict active locales to "en" until hi.json / bn.json are actually translated.
  locales: ["en"],
  defaultLocale: "en",
});
