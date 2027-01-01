import { register } from "node:module";
import { pathToFileURL } from "node:url";
register("/tmp/rt/loader.mjs", pathToFileURL("/tmp/rt/loader.mjs").href);
