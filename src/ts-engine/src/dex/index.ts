// DEX Adapter Module
// Import all adapters to trigger their registerDex() calls
import './lighter';
import './hyperliquid';
import './paper-trading';

export { IDexAdapter } from './adapter-interface';
export * from './types';
export { createDexAdapter, registerDex, getAvailableDexes } from './registry';
