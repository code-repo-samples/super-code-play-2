const { defineConfig } = require('@playwright/test');
module.exports = defineConfig({ testDir: '.', testMatch: '*.spec.js', workers: 1, timeout: 120000 });
