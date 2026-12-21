// SPDX-License-Identifier: Apache-2.0
// Copyright The Collaborative OSCAL Authors.

import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  experimental: { proxyClientMaxBodySize: 100 * 1024 * 1024 },
};

export default nextConfig;
