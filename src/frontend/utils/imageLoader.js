// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0
/*
  * Images come from image-provider through the envoy proxy, on the same origin as the page.
  * A path relative to the page's origin works in the browser and in server-side rendering
  * alike. The upstream loader built an absolute URL from window.location and fell back to
  * http://localhost:8080 during SSR; React keeps server-rendered attributes on hydration,
  * so behind any other host (the lab's public HTTPS URL) icons pointed at localhost and
  * the browser blocked them (mixed content / loopback request).
  */
export default function imageLoader({ src, width, quality }) {
  // We pass down the optimisation request to the image-provider service here, without this, nextJs would try to use internal optimiser which is not working with the external image-provider.
  const path = src.startsWith("/") ? src : `/${src}`;
  return `${path}?w=${width}&q=${quality || 75}`;
}
