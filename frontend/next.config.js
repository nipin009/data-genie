/** @type {import('next').NextConfig} */
// "standalone" builds a minimal server for the container image (server.js plus
// only the node_modules it needs).
const nextConfig = { reactStrictMode: true, output: "standalone", poweredByHeader: false };
module.exports = nextConfig;
