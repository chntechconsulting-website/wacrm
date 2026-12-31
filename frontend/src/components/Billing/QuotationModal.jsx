import React, { useState, useEffect, useMemo } from 'react';
import API from '../../services/api';
import './QuotationModal.css';
import { 
  FileText, 
  Plus, 
  Trash2, 
  Download, 
  Eye,
  Check, 
  X, 
  Building2, 
  User, 
  Phone, 
  Mail, 
  MapPin, 
  CreditCard,
  Sparkles,
  AlertCircle,
  CheckCircle2,
  Cpu,
  ShieldCheck,
  Layers,
  Save
} from 'lucide-react';

import PingoMascot from '../Common/PingoMascot';
import PingoPopupService from '../../services/pingoPopupService';
import { 
  computeInvoice, 
  INDIAN_STATES, 
  COMPANY_DEFAULTS,
  COMPANIES,
  numberToIndianWords
} from '../../utils/billingMoney';
import { splitDescriptionIntoLines } from '../../utils/quotationText';
import { WAHRMS_TERMS_AND_CONDITIONS, BIOMETRIC_TERMS_AND_CONDITIONS, BIOMETRIC_BANK } from '../../utils/quotationTerms';
import {
  calculateBundleQuantity,
  createBundleSubscriptionFields,
  formatBundleDescription,
  getPlanCodeFromItems,
  isBundleSubscriptionItem,
  parseBundleDetail,
  toNonNegativeNumber,
  toPositiveInteger,
  validateBundlePlanLines
} from '../../utils/bundleLineItems';
import {
  FALLBACK_WAHRMS_BUNDLES,
  getBundleLineItems,
  getBundlePlans,
  getDefaultPlanCode,
  getPlanByCode,
  WAHRMS_PACKAGE_CODES
} from '../../utils/billingPackages';
import {
  BIOMETRIC_DEVICE_GROUPS,
  BIOMETRIC_DEVICES,
  FALLBACK_BIOMETRIC_DEVICE_BUNDLES,
  createBiometricDeviceBundle,
  isBiometricDeviceBundle
} from '../../utils/biometricDevices';
import {
  ADDON_PRODUCTS,
  ADDON_PRICING_TYPES,
  ONE_TIME_ADDONS,
  PER_EMPLOYEE_ADDONS,
  createAddonLineItem,
  findAddonLineIndex,
  getAddonByCode,
  isAddonLineItem,
  isPerEmployeeAddon
} from '../../utils/addonProducts';
// pdfmake and the PDF preview modal are heavy (~4.8 MB). They are loaded only
// when the user previews or saves a document, not when the editor opens.
const DocumentPdfPreviewModal = React.lazy(() => import('./PdfPreviewModal'));
const loadPdfGenerators = () => import('../../utils/quotationPdf');
import { getCompanyById, getCompanyDocumentPrefix, resolveIssuerCompanyId } from '../../utils/companyBranding';
import { getCompanyLogo, resolveCompanyLogoRef } from '../../utils/companyLogos';

const DEFAULT_TERMS_QUOTATION = WAHRMS_TERMS_AND_CONDITIONS;

const DEFAULT_TERMS_BIOMETRIC_QUOTATION = BIOMETRIC_TERMS_AND_CONDITIONS;

// Proforma Invoices intentionally carry no Terms & Conditions.
const DEFAULT_TERMS_PROFORMA = '';

const DEFAULT_TERMS_INVOICE = 
`1. Payment received and verified by Finance.
2. Services/goods supplied strictly in accordance with client order.
3. Official Statutory Tax Invoice issued under GST Rules.
4. Subject to Chennai jurisdiction.`;


const DEFAULT_NOTES_QUOTATION = '';

// Kept as an export for existing imports; the actual pricing lives in the
// central add-on catalogue.
export const ADD_ON_SERVICES = ADDON_PRODUCTS;

export const formatItemDescriptionForEditor = (itemOrDesc) => {
  if (!itemOrDesc) return '';
  const raw = typeof itemOrDesc === 'string' ? itemOrDesc : (itemOrDesc.description || itemOrDesc.name || '');
  if (!raw) return '';
  const lines = splitDescriptionIntoLines(raw);
  return lines.join('\n');
};

export const PRESET_SERVICES = ADD_ON_SERVICES;

export const BIOMETRIC_ADD_ON_SERVICES = [
  { 
    name: 'Device Installation',
    description: 'Installation & Calibration', 
    hsn: '998315', 
    rate: 1000, 
    qty: 1, 
    gstRate: 0.18 
  },
  { 
    name: 'Hardware Cloud Sync',
    description: 'Hardware Cloud Sync Bridge', 
    hsn: '998314', 
    rate: 4999, 
    qty: 1, 
    gstRate: 0.18 
  },
  { 
    name: '4G IoT SIM Card',
    description: '4G Data SIM Card with 1-Year IoT Connectivity', 
    hsn: '998412', 
    rate: 1500, 
    qty: 1, 
    gstRate: 0.18 
  },
  { 
    name: 'Biometric AMC Support',
    description: 'Comprehensive Annual Maintenance Contract (AMC)', 
    hsn: '998719', 
    rate: 6000, 
    qty: 1, 
    gstRate: 0.18 
  },
  { 
    name: 'Extra Power Adapter',
    description: '12V 2A Regulated Power Supply Unit', 
    hsn: '85044090', 
    rate: 750, 
    qty: 1, 
    gstRate: 0.18 
  }
];

const FALLBACK_BIOMETRIC_PACKAGES = [
  {
    bundleCode: 'bio_standard',
    category: 'BIOMETRIC',
    name: 'Biometric Standard (MB160 Terminal)',
    tagline: 'Standalone facial & fingerprint terminal with cloud punch sync',
    description: 'Enterprise biometric terminal with face, fingerprint, and RFID recognition, bundled with 4G IoT SIM card, cloud synchronization bridge, and installation.',
    badge: 'Popular Hardware',
    features: [
      'MB160 Face + Fingerprint + RFID Terminal',
      '1x 4G IoT SIM Card Included',
      'Hardware Protocol Bridge & Cloud Sync',
      'Standard Wall Mount & Power Brick',
      'Onsite Hardware Setup & Testing'
    ],
    items: [
      {
        item_code: 'MB160_DEVICE',
        name: 'MB160 Biometric Device',
        description: 'MB160 Biometric Device',
        hsn: '85437099',
        qty: 1,
        rate: 22400,
        gstRate: 0.18,
        discount: 0
      },
      {
        item_code: 'BIO_CLOUD_SYNC',
        name: 'Hardware Cloud Sync Bridge',
        description: 'Hardware Cloud Sync Bridge',
        hsn: '998314',
        qty: 1,
        rate: 4999,
        gstRate: 0.18,
        discount: 0
      },
      {
        item_code: 'DEVICE_INSTALL',
        name: 'Installation & Calibration',
        description: 'Installation & Calibration',
        hsn: '998315',
        qty: 1,
        rate: 1000,
        gstRate: 0.18,
        discount: 0
      }
    ]
  },
  {
    bundleCode: 'bio_atm',
    category: 'BIOMETRIC',
    name: 'WA ATM Biometric Hardware',
    tagline: 'Cost-effective optical attendance machine for offices & retail',
    description: 'WA ATM biometric terminal designed for rapid shift attendance logging, cloud software integration, and effortless deployment.',
    badge: 'Cost Effective',
    features: [
      'WA ATM Machine & Biometric Hardware',
      'Dual Face & Optical Fingerprint Sensor',
      'TCP/IP & Cloud Sync Ready',
      'Wall Mounting & Power Adapter Included',
      'Setup & Device Training Included'
    ],
    items: [
      {
        item_code: 'WA_ATM_HARDWARE',
        name: 'WA ATM Machine Hardware',
        description: 'WA ATM Machine Hardware',
        hsn: '85437099',
        qty: 1,
        rate: 18500,
        gstRate: 0.18,
        discount: 0
      },
      {
        item_code: 'WA_ATM_SETUP',
        name: 'Setup & Deployment',
        description: 'Setup & Deployment',
        hsn: '998315',
        qty: 1,
        rate: 1000,
        gstRate: 0.18,
        discount: 0
      }
    ]
  },
  {
    bundleCode: 'bio_enterprise',
    category: 'BIOMETRIC',
    name: 'Biometric Multi-Location Suite',
    tagline: 'Dual terminal package for branch & multi-door deployments',
    description: 'Complete multi-location biometric setup with dual MB160 terminals, SIM cards, enterprise cloud integration bridge, and multi-device deployment.',
    badge: 'Multi-Door Enterprise',
    features: [
      '2x MB160 Face + Fingerprint + RFID Terminals',
      '2x 4G IoT SIM Cards Included',
      'Multi-Branch Central Cloud Sync Bridge',
      'Centralized Punch Dashboard Setup',
      'Multi-Device Installation & Operator Training'
    ],
    items: [
      {
        item_code: '2X_MB160_DEVICES',
        name: '2x MB160 Biometric Terminals',
        description: '2x MB160 Biometric Terminals',
        hsn: '85437099',
        qty: 1,
        rate: 44800,
        gstRate: 0.18,
        discount: 0
      },
      {
        item_code: 'MULTI_CLOUD_BRIDGE',
        name: 'Multi-Location Cloud Bridge',
        description: 'Multi-Location Cloud Bridge',
        hsn: '998314',
        qty: 1,
        rate: 7500,
        gstRate: 0.18,
        discount: 0
      },
      {
        item_code: 'MULTI_INSTALL',
        name: 'Multi-Device Deployment',
        description: 'Multi-Device Deployment',
        hsn: '998315',
        qty: 1,
        rate: 2000,
        gstRate: 0.18,
        discount: 0
      }
    ]
  }
];

export const FALLBACK_BIOMETRIC_BUNDLES = [
  ...FALLBACK_BIOMETRIC_PACKAGES,
  ...FALLBACK_BIOMETRIC_DEVICE_BUNDLES
];

export const ALL_FALLBACK_BUNDLES = [
  ...FALLBACK_WAHRMS_BUNDLES.map(b => ({ ...b, category: 'WAHRMS' })),
  ...FALLBACK_BIOMETRIC_BUNDLES.map(b => ({ ...b, category: 'BIOMETRIC' }))
];

const buildSavedLineItem = (item, idx, incomingBundle, isBio) => {
  const rawDescription = item.description || item.name || '';
  const parsed = parseBundleDetail(rawDescription);
  const isBundleItem = item.isBundleItem !== undefined
    ? Boolean(item.isBundleItem)
    : Boolean(item.bundleId || (incomingBundle && idx < 2));
  const isBundleDetail = Boolean(item.isBundleDetail) || isBundleSubscriptionItem({
    ...item,
    isBundleItem,
    description: rawDescription
  });

  const durationMonths = item.durationMonths ?? item.duration_months ?? parsed.durationMonths ?? '';
  const onboardingCount = item.onboardingCount ?? item.onboarding_count ?? parsed.onboardingCount ?? '';
  const rate = Number(item.rate ?? item.unitPrice ?? item.price ?? 0);
  const planName = String(item.planName || item.plan_name || parsed.planName || '').trim();
  const planCode = String(
    item.planCode || item.plan_code || getPlanCodeFromItems([{ ...item, description: rawDescription }]) || ''
  ).toLowerCase();
  const isCustomPlan = planCode === 'custom';
  const baseDescription = item.baseDescription || parsed.baseDescription || rawDescription;
  const hasStructuredFields = item.durationMonths !== undefined
    || item.duration_months !== undefined
    || item.onboardingCount !== undefined
    || item.onboarding_count !== undefined;
  const savedQty = Number(item.qty ?? item.quantity ?? 1);
  const addonCode = String(item.addonCode || item.addon_code || '').toLowerCase();
  const addon = getAddonByCode(addonCode);
  const isAddon = Boolean(item.isAddon || item.is_addon || addonCode);
  const isRecurringAddon = isAddon && isPerEmployeeAddon({
    ...item,
    addonCode: addonCode || addon?.code || '',
    pricingType: item.pricingType || item.pricing_type || addon?.pricingType || ''
  });
  const addonHasStructuredDetails = isRecurringAddon && (
    toPositiveInteger(durationMonths) !== null || toPositiveInteger(onboardingCount) !== null
  );
  const addonBaseDescription = String(
    item.name || addon?.name || parsed.baseDescription || rawDescription
  ).split(/\r?\n/)[0].trim();

  return {
    id: item.id || Date.now() + idx,
    isBundleItem,
    isBundleDetail,
    bundleId: item.bundleId || item.bundle_id || (isBundleItem ? incomingBundle : null),
    itemCode: item.itemCode || item.item_code || '',
    addonCode,
    isAddon,
    is_addon: isAddon,
    pricingType: item.pricingType || item.pricing_type || addon?.pricingType || '',
    billingUnit: item.billingUnit || item.billing_unit || addon?.billingUnit || '',
    name: item.name || (addon ? addon.name : ''),
    baseDescription,
    planCode: isBundleDetail ? planCode : '',
    planName: isBundleDetail ? planName : '',
    planRate: isBundleDetail ? (isCustomPlan ? null : rate) : null,
    isCustomPlan: isBundleDetail && isCustomPlan,
    durationMonths,
    onboardingCount,
    description: isBundleDetail
      ? formatBundleDescription({ baseDescription, planName, durationMonths, onboardingCount, unitPrice: rate })
      : isRecurringAddon
        ? (addonHasStructuredDetails
            ? formatBundleDescription({
                baseDescription: addonBaseDescription,
                durationMonths,
                onboardingCount,
                unitPrice: rate
              })
            : addonBaseDescription)
        : isAddon
          ? addonBaseDescription
          : formatItemDescriptionForEditor(rawDescription),
    hsn: item.hsn || item.hsnCode || addon?.hsn || (isBio ? '85437099' : '998314'),
    qty: isBundleDetail
      ? savedQty
      : Number(item.qty ?? item.quantity ?? 1),
    rate,
    gstRate: item.gstRate !== undefined ? Number(item.gstRate) : (addon ? Number(addon.gstRate) : 0.18),
    discount: Number(item.discount ?? 0),
    quantityMode: isBundleDetail
      ? (item.quantityMode || (hasStructuredFields ? 'auto' : 'saved'))
      : isRecurringAddon
        ? (item.quantityMode || (addonHasStructuredDetails ? 'auto' : 'manual'))
        : 'manual'
  };
};

let bundleLineIdSequence = 0;

const buildMasterBundleLineItem = (item, idx, bundleCode, isBio, planCode = '', bundlePlans = []) => {
  const bundleMarker = {
    ...item,
    isBundleItem: true,
    bundleId: bundleCode
  };
  const isBundleDetail = isBundleSubscriptionItem(bundleMarker);
  bundleLineIdSequence += 1;
  const baseFields = {
    id: `${bundleCode || 'bundle'}-${Date.now()}-${idx}-${bundleLineIdSequence}`,
    isBundleItem: true,
    isBundleDetail,
    bundleId: bundleCode,
    itemCode: item.item_code || item.itemCode || '',
    name: item.name || '',
    hsn: item.hsn || (isBio ? '85437099' : '998314'),
    gstRate: item.gstRate !== undefined ? Number(item.gstRate) : 0.18,
    discount: Number(item.discount || 0)
  };

  if (isBundleDetail) {
    const detailFields = createBundleSubscriptionFields(item, planCode, bundlePlans);
    return {
      ...baseFields,
      ...detailFields,
      quantityMode: 'auto'
    };
  }

  return {
    ...baseFields,
    baseDescription: '',
    durationMonths: '',
    onboardingCount: '',
    description: formatItemDescriptionForEditor(item.description || item.name || ''),
    qty: Number(item.qty !== undefined ? item.qty : 1),
    rate: Number(item.rate !== undefined ? item.rate : 0),
    quantityMode: 'manual'
  };
};

const normalizeBundleCodeValue = (value) => String(value || '').trim();

const findBundleByCode = (bundleList, bundleCode) => {
  const code = normalizeBundleCodeValue(bundleCode);
  if (!code || !Array.isArray(bundleList)) return null;
  return bundleList.find(
    (bundle) => normalizeBundleCodeValue(bundle?.bundleCode || bundle?.bundle_code) === code
  ) || null;
};

const resolveBundleSource = (bundle, knownBundles = []) => {
  if (Array.isArray(bundle?.items) && bundle.items.length > 0) return bundle;
  const bCode = normalizeBundleCodeValue(bundle?.bundleCode || bundle?.bundle_code);
  const known = findBundleByCode(knownBundles, bCode);
  if (known && Array.isArray(known.items) && known.items.length > 0) return known;
  const fallback = findBundleByCode(ALL_FALLBACK_BUNDLES, bCode);
  if (fallback && Array.isArray(fallback.items) && fallback.items.length > 0) return fallback;
  return known || fallback || bundle || {};
};

const getBundleSourceByCode = (bundleCode, knownBundles = []) => {
  const code = normalizeBundleCodeValue(bundleCode);
  const known = findBundleByCode(knownBundles, code);
  if (known && Array.isArray(known.items) && known.items.length > 0) return known;
  const fallback = findBundleByCode(ALL_FALLBACK_BUNDLES, code);
  if (fallback && Array.isArray(fallback.items) && fallback.items.length > 0) return fallback;
  return known || fallback || null;
};

const resolveBundlePlanCode = (bundleCode, requestedPlan, knownBundles = []) => {
  const source = getBundleSourceByCode(bundleCode, knownBundles);
  const plans = source ? getBundlePlans(source) : [];
  const requested = String(requestedPlan || '').trim().toLowerCase();
  return getPlanByCode(plans, requested)?.code
    || getDefaultPlanCode(plans)
    || requested;
};

const buildInitialBundleSelection = (data = {}, knownBundles = []) => {
  const savedItems = Array.isArray(data.lineItems) ? data.lineItems : [];
  const lineBundleCodes = [];
  const linePlans = {};
  savedItems.forEach((item) => {
    const bundleCode = normalizeBundleCodeValue(item?.bundleId || item?.bundle_id);
    if (!bundleCode) return;
    if (!lineBundleCodes.includes(bundleCode)) lineBundleCodes.push(bundleCode);
    const planCode = String(
      item?.planCode || item?.plan_code || getPlanCodeFromItems([item]) || ''
    ).trim().toLowerCase();
    if (planCode && !linePlans[bundleCode]) linePlans[bundleCode] = planCode;
  });

  const explicitBundles = (Array.isArray(data.selectedBundles)
    ? data.selectedBundles
    : (Array.isArray(data.selected_bundles) ? data.selected_bundles : []))
    .map(normalizeBundleCodeValue)
    .filter(Boolean);
  const explicitBundle = normalizeBundleCodeValue(data.selectedBundle || data.selected_bundle);
  const legacyPlan = String(
    data.selectedPlan || data.selected_plan || getPlanCodeFromItems(savedItems) || ''
  ).trim().toLowerCase();
  const category = String(data.productCategory || data.product_category || 'wahrms').toLowerCase();

  let bundleCodes = [];
  if (lineBundleCodes.length > 0) {
    bundleCodes = lineBundleCodes;
  } else if (explicitBundles.length > 0) {
    bundleCodes = explicitBundles;
  } else if (explicitBundle) {
    bundleCodes = [explicitBundle];
  }
  if (bundleCodes.length === 0 && savedItems.length === 0) {
    bundleCodes = [category === 'biometric' ? 'bio_standard' : 'hr_atm'];
  }
  bundleCodes = Array.from(new Set(bundleCodes));

  const plans = {};
  bundleCodes.forEach((code, index) => {
    const requestedPlan = linePlans[code] || (index === 0 ? legacyPlan : '') || '';
    plans[code] = resolveBundlePlanCode(code, requestedPlan, knownBundles);
  });
  return { bundleCodes, plans };
};

const applyBundlePlanToItems = (items = [], bundleCode, plan) => {
  const bCode = normalizeBundleCodeValue(bundleCode);
  if (!plan || !bCode) return items;
  return items.map((item) => {
    if (!item.isBundleDetail) return item;
    if (normalizeBundleCodeValue(item.bundleId || item.bundle_id) !== bCode) return item;

    const isAlreadyCustom = String(item.planCode || '').toLowerCase() === 'custom';
    const nextRate = plan.isCustom
      ? (isAlreadyCustom ? item.rate : '')
      : plan.rate;
    const updated = {
      ...item,
      planCode: plan.code,
      planName: plan.name,
      planRate: plan.isCustom ? null : plan.rate,
      isCustomPlan: Boolean(plan.isCustom),
      rate: nextRate
    };

    updated.description = formatBundleDescription({
      baseDescription: updated.baseDescription,
      planName: updated.planName,
      durationMonths: updated.durationMonths,
      onboardingCount: updated.onboardingCount,
      unitPrice: updated.rate
    });
    return updated;
  });
};

const applyUpsellLicenceCountToItems = (items = [], rawCount) => {
  const count = toPositiveInteger(rawCount);
  if (!count) return items;
  return items.map((item) => {
    if (!item.isBundleDetail && !isPerEmployeeAddon(item)) return item;
    const duration = toPositiveInteger(item.durationMonths) || 12;
    const updated = {
      ...item,
      durationMonths: duration,
      onboardingCount: count,
      qty: duration * count,
      quantityMode: 'auto'
    };
    if (updated.isBundleDetail) {
      updated.description = formatBundleDescription({
        baseDescription: updated.baseDescription || updated.name || 'WAHRMS Subscription',
        planName: updated.planName,
        durationMonths: duration,
        onboardingCount: count,
        unitPrice: updated.rate
      });
    } else {
      const addonTitle = String(
        updated.name || updated.baseDescription || updated.description || 'Add-on'
      ).split(/\r?\n/)[0].trim();
      updated.description = formatBundleDescription({
        baseDescription: addonTitle,
        durationMonths: duration,
        onboardingCount: count,
        unitPrice: updated.rate
      });
    }
    return updated;
  });
};

const findBaseSubscriptionRawItems = (context) => {
  const base = context?.baseDocument;
  if (!base) return [];
  if (Array.isArray(base.lineItems) && base.lineItems.length > 0) {
    return base.lineItems;
  }
  const history = Array.isArray(context?.history) ? context.history : [];
  const baseId = Number(base.rawId ?? base.id);
  const match = history.find((doc) => {
    const docId = Number(doc.rawId ?? String(doc.id || '').replace('local_', ''));
    return docId && docId === baseId;
  });
  return Array.isArray(match?.lineItems) ? match.lineItems : [];
};

const buildUpsellInitialLineItems = ({
  context,
  initialData,
  bundles,
  category,
  addedCount
}) => {
  const pricing = context?.pricing || {};
  const base = context?.baseDocument || {};
  const isBio = String(category || '').toLowerCase() === 'biometric';
  const bundleCode = normalizeBundleCodeValue(
    pricing.bundleCode
      || base.selectedBundle
      || initialData.selectedBundle
      || initialData.selected_bundle
      || (isBio ? 'bio_standard' : 'hr_atm')
  );
  const planCode = String(
    pricing.planCode
      || initialData.selectedPlan
      || initialData.selected_plan
      || ''
  ).trim().toLowerCase();
  const duration = toPositiveInteger(pricing.durationMonths) || 12;
  const count = toPositiveInteger(addedCount) || '';

  const rawBaseItems = findBaseSubscriptionRawItems(context);
  let built = [];
  if (rawBaseItems.length > 0) {
    const mapped = rawBaseItems.map((item, idx) =>
      buildSavedLineItem(item, idx, bundleCode, isBio)
    );
    built = mapped.filter((item) => item.isBundleDetail);
  }

  if (built.length === 0) {
    const source = getBundleSourceByCode(bundleCode, bundles);
    if (source) {
      const availablePlans = getBundlePlans(source);
      const resolvedPlan = getPlanByCode(availablePlans, planCode)
        || getPlanByCode(availablePlans, getDefaultPlanCode(availablePlans));
      const effectivePlanCode = resolvedPlan?.code || planCode || getDefaultPlanCode(availablePlans);
      const bundleItems = getBundleLineItems({ ...source, bundleCode }).map((item, idx) =>
        buildMasterBundleLineItem(item, idx, bundleCode, isBio, effectivePlanCode, availablePlans)
      );
      built = bundleItems.filter((item) => item.isBundleDetail);
    }
  }

  if (built.length === 0) {
    built = [{
      id: `upsell-subscription-${Date.now()}`,
      isBundleItem: true,
      isBundleDetail: true,
      bundleId: bundleCode || null,
      itemCode: 'UPSELL_SUB',
      name: 'Additional Employee Licences',
      baseDescription: pricing.baseDescription || 'WAHRMS Subscription — Additional Employees',
      planCode: planCode || 'custom',
      planName: pricing.planName || 'Custom',
      planRate: null,
      isCustomPlan: !planCode || planCode === 'custom',
      durationMonths: duration,
      onboardingCount: count,
      qty: count ? duration * count : 0,
      rate: pricing.unitPrice ?? '',
      hsn: isBio ? '85437099' : '998314',
      gstRate: 0.18,
      discount: 0,
      quantityMode: 'auto',
      description: formatBundleDescription({
        baseDescription: pricing.baseDescription || 'WAHRMS Subscription — Additional Employees',
        planName: pricing.planName || 'Custom',
        durationMonths: duration,
        onboardingCount: count,
        unitPrice: pricing.unitPrice ?? ''
      })
    }];
  }

  const unitPrice = Number(pricing.unitPrice);
  const hasUnitPrice = Number.isFinite(unitPrice) && unitPrice > 0;
  return built.map((item) => {
    const nextDuration = toPositiveInteger(item.durationMonths) || duration;
    const nextCount = count || toPositiveInteger(item.onboardingCount) || '';
    const nextRate = hasUnitPrice ? unitPrice : item.rate;
    const planCodeValue = item.planCode || planCode || '';
    const planNameValue = item.planName || pricing.planName || '';
    const updated = {
      ...item,
      bundleId: item.bundleId || bundleCode || null,
      isBundleItem: true,
      isBundleDetail: true,
      planCode: planCodeValue,
      planName: planNameValue,
      durationMonths: nextDuration,
      onboardingCount: nextCount,
      rate: nextRate,
      qty: nextCount ? nextDuration * nextCount : 0,
      quantityMode: 'auto'
    };
    updated.description = formatBundleDescription({
      baseDescription: updated.baseDescription || updated.name || 'WAHRMS Subscription',
      planName: updated.planName,
      durationMonths: updated.durationMonths,
      onboardingCount: updated.onboardingCount,
      unitPrice: updated.rate
    });
    return updated;
  });
};

export default function QuotationModal({
  isOpen,
  onClose,
  initialData = {},
  onSuccess,
  isUpsell = false,
  upsellContext = null
}) {
  const isUpsellMode = Boolean(
    isUpsell
    || initialData?.isUpsell
    || initialData?.is_upsell
    || upsellContext
    || initialData?.upsellContext
  );
  const resolvedUpsellContext = upsellContext || initialData?.upsellContext || null;
  const isEditMode = Boolean(initialData?.id || initialData?.docId);
  const upsellSummary = resolvedUpsellContext?.summary || {};
  const upsellBaseDoc = resolvedUpsellContext?.baseDocument || null;
  const resolvedUpsellLeadId = initialData.leadId
    ?? upsellBaseDoc?.leadId
    ?? resolvedUpsellContext?.customer?.convertedFromLead
    ?? null;
  const resolvedUpsellCustomerId = initialData.customerId
    ?? resolvedUpsellContext?.customer?.id
    ?? null;
  const resolvedUpsellParentId = resolvedUpsellContext?.parentQuotationId
    ?? upsellBaseDoc?.rawId
    ?? initialData.parentQuotationId
    ?? initialData.parent_quotation_id
    ?? null;
  const resolvedUpsellOriginalLicences = upsellSummary.originalEmployeeCount
    ?? upsellBaseDoc?.licenceCount
    ?? initialData.upsellOriginalLicences
    ?? initialData.upsell_original_licences
    ?? null;
  const upsellBaseNumber = resolvedUpsellContext?.parentQuotationNumber
    || upsellBaseDoc?.number
    || initialData.parentQuotationNumber
    || initialData.parent_quotation_number
    || null;

  const getLoggedInUser = () => {
    try {
      const saved = localStorage.getItem('crm_user');
      if (saved) return JSON.parse(saved);
    } catch (_) {}
    return null;
  };

  const currentUser = getLoggedInUser();
  const getLoggedInUserName = () => currentUser?.full_name || currentUser?.name || currentUser?.username || 'Ketziaya';
  const userRole = (currentUser?.role || '').toUpperCase();
  const isFinance = userRole === 'FINANCE';
  const isFinanceOrAdmin = userRole === 'ADMIN' || userRole === 'FINANCE';

  const [docType, setDocType] = useState(() => (
    isUpsellMode ? 'proforma' : (initialData.docType || 'quotation')
  ));
  const [selectedCompanyId, setSelectedCompanyId] = useState(() => resolveIssuerCompanyId(initialData));
  const [customerName, setCustomerName] = useState(initialData.name || initialData.customerName || '');
  const [companyName, setCompanyName] = useState(initialData.company || initialData.companyName || '');
  const [phone, setPhone] = useState(initialData.phone || '');
  const [email, setEmail] = useState(initialData.email || '');
  const [address, setAddress] = useState(initialData.address || initialData.location || '');
  const [state, setState] = useState(initialData.state || 'Tamil Nadu');
  const [stateCode, setStateCode] = useState('33');
  const [gstin, setGstin] = useState(initialData.gstin || '');
  const [preparedBy, setPreparedBy] = useState(() => initialData.preparedBy || initialData.employeeName || getLoggedInUserName());

  // Product category: 'wahrms' or 'biometric'
  const [productCategory, setProductCategory] = useState(
    (initialData.productCategory || initialData.product_category || 'wahrms').toLowerCase()
  );
  const [allowDuplicateIntent, setAllowDuplicateIntent] = useState(Boolean(initialData.allowDuplicate));
  const [upsellAddedLicences, setUpsellAddedLicences] = useState(() => {
    const initial = initialData.upsellAddedLicences ?? initialData.upsell_added_licences ?? '';
    return initial ? String(initial) : '';
  });
  const [previewDocData, setPreviewDocData] = useState(null);
  const [showPreviewModal, setShowPreviewModal] = useState(false);

  // Manageable Product Bundle Master state (WAHRMS & Biometric)
  const [bundles, setBundles] = useState(ALL_FALLBACK_BUNDLES);
  const [bundlesLoading, setBundlesLoading] = useState(false);
  const [bundlesError, setBundlesError] = useState(null);
  const initialBundleSelection = buildInitialBundleSelection(initialData, bundles);
  const [selectedBundles, setSelectedBundles] = useState(initialBundleSelection.bundleCodes);
  const [bundlePlans, setBundlePlans] = useState(initialBundleSelection.plans);
  const [biometricDeviceGroup, setBiometricDeviceGroup] = useState('all');

  // Resolve every price-list device against the live bundle master, falling
  // back to the verified local catalogue when the API has not seeded a device.
  const biometricDeviceBundles = BIOMETRIC_DEVICES.map((device, index) => {
    const serverBundle = bundles.find(
      (bundle) => (bundle.bundleCode || bundle.bundle_code) === device.code
    );
    const fallbackBundle = FALLBACK_BIOMETRIC_DEVICE_BUNDLES.find(
      (bundle) => bundle.bundleCode === device.code
    ) || createBiometricDeviceBundle(device, index);
    const bundle = serverBundle && Array.isArray(serverBundle.items) && serverBundle.items.length > 0
      ? serverBundle
      : fallbackBundle;
    const rate = Number(bundle.items?.[0]?.rate ?? device.price ?? 0);
    return { ...device, bundle, rate };
  });

  const visibleBiometricDevices = biometricDeviceGroup === 'all'
    ? biometricDeviceBundles
    : biometricDeviceBundles.filter((device) => device.group === biometricDeviceGroup);


  // Fetch bundles from backend master API with graceful fallback handling
  useEffect(() => {
    let isMounted = true;
    const fetchBundles = async () => {
      try {
        setBundlesLoading(true);
        setBundlesError(null);
        const res = await API.get('/integrations/waquote/bundles', {
          params: { category: 'all' },
          // Bundle master changes rarely; reuse it across modal opens so the
          // studio opens instantly. Mutations invalidate the GET cache anyway.
          cacheTTL: 10 * 60 * 1000,
        });
        if (res.data?.ok && Array.isArray(res.data.bundles) && res.data.bundles.length > 0) {
          if (isMounted) {
            setBundles(res.data.bundles);
          }
        }
      } catch (err) {
        console.warn('Failed to load bundles from server, using local master:', err);
        if (isMounted) {
          setBundlesError('Backend bundle master unavailable. Loaded verified bundle configuration.');
          setBundles(ALL_FALLBACK_BUNDLES);
        }
      } finally {
        if (isMounted) setBundlesLoading(false);
      }
    };
    if (isOpen) {
      fetchBundles();
    }
    return () => { isMounted = false; };
  }, [isOpen]);

  // If this document is an official Tax Invoice and the current user is NOT in the Finance team, force read-only mode
  const isTaxInvoice = (docType === 'invoice') || ((initialData.docType || '').toLowerCase() === 'invoice');
  const isReadOnly = isTaxInvoice && !isFinance;

  // Synchronize state whenever modal opens or initialData changes
  useEffect(() => {
    if (isOpen) {
      const type = isUpsellMode ? 'proforma' : (initialData.docType || 'quotation').toLowerCase();
      setDocType(type);
      const incomingCompany = resolveIssuerCompanyId(initialData);
      setSelectedCompanyId(incomingCompany);
      setCustomerName(initialData.customerName || initialData.name || '');
      setCompanyName(initialData.companyName || initialData.company || '');
      setPhone(initialData.phone || '');
      setEmail(initialData.email || '');
      setAddress(initialData.address || initialData.location || '');
      const curState = initialData.state || 'Tamil Nadu';
      setState(curState);
      const curStateCode = initialData.stateCode || (INDIAN_STATES.find(s => s.name.toLowerCase() === curState.toLowerCase())?.code || '33');
      setStateCode(curStateCode);
      setGstin(initialData.gstin || '');
      setPreparedBy(initialData.preparedBy || initialData.employeeName || getLoggedInUserName());

      const upsellPricing = resolvedUpsellContext?.pricing || {};
      const incomingCategory = (
        initialData.productCategory
        || initialData.product_category
        || upsellPricing.productCategory
        || getCompanyById(incomingCompany)?.productCategory
        || 'wahrms'
      ).toLowerCase();
      setProductCategory(incomingCategory);
      setAllowDuplicateIntent(Boolean(initialData.allowDuplicate));
      const initialAddedLicences = initialData.upsellAddedLicences ?? initialData.upsell_added_licences ?? '';
      setUpsellAddedLicences(initialAddedLicences ? String(initialAddedLicences) : '');

      const incomingBundle = initialData.selectedBundle || initialData.selected_bundle || null;
      const selection = buildInitialBundleSelection(initialData, bundles);
      setSelectedBundles(selection.bundleCodes);
      setBundlePlans(selection.plans);

      if (initialData.lineItems && Array.isArray(initialData.lineItems) && initialData.lineItems.length > 0) {
        const isBio = incomingCategory === 'biometric';
        setLineItems(initialData.lineItems.map((item, idx) => buildSavedLineItem(item, idx, incomingBundle, isBio)));
      } else if (isUpsellMode && !isEditMode) {
        setLineItems(buildUpsellInitialLineItems({
          context: resolvedUpsellContext,
          initialData,
          bundles,
          category: incomingCategory,
          addedCount: initialAddedLicences
        }));
      } else {
        const isBio = incomingCategory === 'biometric';
        const builtItems = [];
        selection.bundleCodes.forEach((bCode) => {
          const source = getBundleSourceByCode(bCode, bundles);
          if (!source) return;
          const availablePlans = getBundlePlans(source);
          const targetPlanCode = selection.plans[bCode] || getDefaultPlanCode(availablePlans);
          const items = getBundleLineItems({ ...source, bundleCode: bCode });
          items.forEach((itm, idx) => {
            builtItems.push(buildMasterBundleLineItem(itm, idx, bCode, isBio, targetPlanCode, availablePlans));
          });
        });
        setLineItems(builtItems);
      }

      setTerms(
        type === 'proforma'
          ? ''
          : (initialData.terms !== undefined
            ? initialData.terms
            : (type === 'invoice' ? DEFAULT_TERMS_INVOICE : (incomingCategory === 'biometric' ? DEFAULT_TERMS_BIOMETRIC_QUOTATION : DEFAULT_TERMS_QUOTATION)))
      );
      setNotes(
        initialData.notes !== undefined
          ? initialData.notes
          : DEFAULT_NOTES_QUOTATION
      );
      setError('');
      setSuccessMsg('');
      setSavedDocId(initialData?.id || initialData?.docId || null);
      setPendingSaveStatus('issued');
    }
  }, [isOpen, initialData]);


  const activeCompany = getCompanyById(selectedCompanyId) || COMPANY_DEFAULTS;
  const initialIssuerCompanyId = resolveIssuerCompanyId(initialData);
  const isSavedIssuerSelected = selectedCompanyId === initialIssuerCompanyId;
  const savedIssuer = initialData.issuer || {};
  const savedLogoRef = initialData.logoRef || initialData.logo_ref || savedIssuer.logoRef || null;
  const savedIssuerGstin = initialData.issuerGstin || initialData.issuer_gstin || savedIssuer.gstin || null;
  const savedIssuerPan = initialData.issuerPan || initialData.issuer_pan || savedIssuer.pan || null;
  const savedDocumentPrefix = initialData.documentPrefix || initialData.document_prefix || savedIssuer.documentPrefix || null;
  const issuerLogoRef = resolveCompanyLogoRef(
    selectedCompanyId,
    isSavedIssuerSelected ? savedLogoRef : null
  );
  const issuerLogo = issuerLogoRef ? getCompanyLogo(selectedCompanyId, issuerLogoRef) : null;
  const issuerGstin = (isSavedIssuerSelected && savedIssuerGstin) || activeCompany.gstin;
  const issuerPan = (isSavedIssuerSelected && savedIssuerPan) || activeCompany.pan;
  const issuerDocumentPrefix = (isSavedIssuerSelected && savedDocumentPrefix)
    || getCompanyDocumentPrefix(selectedCompanyId, docType);
  const isBiometricDoc = String(productCategory || '').trim().toLowerCase() === 'biometric';
  const bankSnapshot = isBiometricDoc && (docType === 'po' || docType === 'proforma')
    ? BIOMETRIC_BANK
    : activeCompany.bank;

  // Initialize line items
  const [lineItems, setLineItems] = useState(() => {
    const initialCategory = (
      initialData.productCategory
      || initialData.product_category
      || resolvedUpsellContext?.pricing?.productCategory
      || 'wahrms'
    ).toLowerCase();
    if (initialData.lineItems && initialData.lineItems.length > 0) {
      const incomingBundle = initialData.selectedBundle || initialData.selected_bundle || null;
      return initialData.lineItems.map((item, idx) => buildSavedLineItem(item, idx, incomingBundle, initialCategory === 'biometric'));
    }
    if (isUpsellMode && !isEditMode) {
      const initialAdded = initialData.upsellAddedLicences ?? initialData.upsell_added_licences ?? '';
      return buildUpsellInitialLineItems({
        context: resolvedUpsellContext,
        initialData,
        bundles,
        category: initialCategory,
        addedCount: initialAdded
      });
    }
    const isBio = initialCategory === 'biometric';
    const builtItems = [];
    initialBundleSelection.bundleCodes.forEach((bCode) => {
      const source = getBundleSourceByCode(bCode, bundles);
      if (!source) return;
      const availablePlans = getBundlePlans(source);
      const targetPlanCode = initialBundleSelection.plans[bCode] || getDefaultPlanCode(availablePlans);
      const items = getBundleLineItems({ ...source, bundleCode: bCode });
      items.forEach((itm, idx) => {
        builtItems.push(buildMasterBundleLineItem(itm, idx, bCode, isBio, targetPlanCode, availablePlans));
      });
    });
    return builtItems;
  });

  const [terms, setTerms] = useState(() =>
    docType === 'proforma'
      ? ''
      : (docType === 'invoice' ? DEFAULT_TERMS_INVOICE : (productCategory === 'biometric' ? DEFAULT_TERMS_BIOMETRIC_QUOTATION : DEFAULT_TERMS_QUOTATION))
  );
  const [notes, setNotes] = useState(() => initialData.notes || DEFAULT_NOTES_QUOTATION);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [successMsg, setSuccessMsg] = useState('');
  const [savedDocId, setSavedDocId] = useState(initialData?.id || initialData?.docId || null);
  const [pendingSaveStatus, setPendingSaveStatus] = useState('issued');

  const initialDocStatus = String(initialData?.status || '').toLowerCase();
  const isExistingDraft = initialDocStatus === 'draft';
  const activeDocId = savedDocId || initialData?.id || initialData?.docId || null;

  // Auto-update state code when state changes
  useEffect(() => {
    const found = INDIAN_STATES.find(s => s.name.toLowerCase() === state.toLowerCase());
    if (found) {
      setStateCode(found.code);
    } else {
      setStateCode('33');
    }
  }, [state]);

  // Tax mode: stateCode 33 is Tamil Nadu intra-state
  const taxMode = stateCode === '33' ? 'intra' : 'inter';

  // Compute live tax totals
  const calc = useMemo(() => {
    return computeInvoice(lineItems, taxMode, true);
  }, [lineItems, taxMode]);

  const selectedAddonCodes = new Set(
    lineItems
      .filter(isAddonLineItem)
      .map((item) => String(item.addonCode || item.addon_code || '').toLowerCase())
      .filter(Boolean)
  );

  // Update terms on docType toggle
  const handleTypeChange = (newType) => {
    if (isUpsellMode) {
      setError('Additional purchases are issued as a Proforma Invoice only.');
      return;
    }
    if (newType === 'invoice' && !isFinance) {
      setError('Tax Invoices can only be created and issued by the Finance Team.');
      return;
    }
    setError('');
    setDocType(newType);
    if (newType === 'proforma') {
      setTerms(DEFAULT_TERMS_PROFORMA);
    } else if (newType === 'invoice') {
      setTerms(DEFAULT_TERMS_INVOICE);
    } else {
      setTerms(productCategory === 'biometric' ? DEFAULT_TERMS_BIOMETRIC_QUOTATION : DEFAULT_TERMS_QUOTATION);
    }
  };

  // Bundle Selection Handler: adds packages to the quotation without
  // disturbing already-selected packages, edits, custom lines, or add-ons.
  const handleSelectBundle = (bundle, planCode = null) => {
    const bCode = normalizeBundleCodeValue(bundle?.bundleCode || bundle?.bundle_code);
    if (!bCode) return;
    const bundleSource = resolveBundleSource(bundle, bundles);
    const availablePlans = getBundlePlans(bundleSource);
    const isAlreadySelected = selectedBundles.includes(bCode);
    const requestedPlan = planCode || (isAlreadySelected ? bundlePlans[bCode] : '');
    const plan = getPlanByCode(availablePlans, requestedPlan)
      || getPlanByCode(availablePlans, getDefaultPlanCode(availablePlans));
    const targetPlanCode = plan?.code || String(requestedPlan || '').toLowerCase();

    setSelectedBundles(prev => (prev.includes(bCode) ? prev : [...prev, bCode]));
    setBundlePlans(prev => {
      const nextPlanCode = targetPlanCode || prev[bCode] || '';
      if ((prev[bCode] || '') === nextPlanCode) return prev;
      return { ...prev, [bCode]: nextPlanCode };
    });
    const bundleCategory = bundleSource.category || bundle?.category;
    if (bundleCategory) {
      setProductCategory(String(bundleCategory).toLowerCase());
    }

    const hasExistingBundleLines = lineItems.some(
      item => normalizeBundleCodeValue(item.bundleId || item.bundle_id) === bCode
    );
    if (isAlreadySelected && hasExistingBundleLines) {
      if (planCode && plan) {
        setLineItems(prev => applyBundlePlanToItems(prev, bCode, plan));
      }
      return;
    }

    // Build new bundle items from the selected package master (Biometric
    // Integration is normalized to Biometric + Payroll by getBundleLineItems).
    const isBio = String(bundleCategory || productCategory || '').toUpperCase() === 'BIOMETRIC';
    const newBundleItems = getBundleLineItems({ ...bundleSource, bundleCode: bCode }).map((itm, idx) =>
      buildMasterBundleLineItem(itm, idx, bCode, isBio, targetPlanCode, availablePlans)
    );

    setLineItems(prev => {
      const hasBundleLines = prev.some(
        item => normalizeBundleCodeValue(item.bundleId || item.bundle_id) === bCode
      );
      if (hasBundleLines) return prev;
      const otherBundleItems = prev.filter(item => {
        if (!item.isBundleItem && !item.bundleId) return false;
        return normalizeBundleCodeValue(item.bundleId || item.bundle_id) !== bCode;
      });
      const customItems = prev.filter(item => !item.isBundleItem && !item.bundleId);
      return [...otherBundleItems, ...newBundleItems, ...customItems];
    });
  };

  // Plan changes keep the entered duration/onboardings and only re-price the
  // subscription line of that package. Selecting a plan on an unselected card
  // adds that package with the chosen plan.
  const handleSelectPlan = (bundle, planCode) => {
    const bCode = normalizeBundleCodeValue(bundle?.bundleCode || bundle?.bundle_code);
    if (!bCode) return;
    if (!selectedBundles.includes(bCode)) {
      handleSelectBundle(bundle, planCode);
      return;
    }

    const bundleSource = resolveBundleSource(bundle, bundles);
    const plan = getPlanByCode(getBundlePlans(bundleSource), planCode);
    if (!plan) return;

    setBundlePlans(prev => (prev[bCode] === plan.code ? prev : { ...prev, [bCode]: plan.code }));
    setLineItems(prev => applyBundlePlanToItems(prev, bCode, plan));
  };

  const replaceWithBundle = (bundle, planCode = null) => {
    const bCode = normalizeBundleCodeValue(bundle?.bundleCode || bundle?.bundle_code);
    if (!bCode) return;
    const bundleSource = resolveBundleSource(bundle, bundles);
    const availablePlans = getBundlePlans(bundleSource);
    const requestedPlan = planCode || '';
    const plan = getPlanByCode(availablePlans, requestedPlan)
      || getPlanByCode(availablePlans, getDefaultPlanCode(availablePlans));
    const targetPlanCode = plan?.code || String(requestedPlan || '').toLowerCase();

    setSelectedBundles([bCode]);
    setBundlePlans({ [bCode]: targetPlanCode });
    const bundleCategory = bundleSource.category || bundle?.category;
    if (bundleCategory) {
      setProductCategory(String(bundleCategory).toLowerCase());
    }
    const isBio = String(bundleCategory || productCategory || '').toUpperCase() === 'BIOMETRIC';
    const newBundleItems = getBundleLineItems({ ...bundleSource, bundleCode: bCode }).map((itm, idx) =>
      buildMasterBundleLineItem(itm, idx, bCode, isBio, targetPlanCode, availablePlans)
    );
    const customItems = lineItems.filter(item => !item.isBundleItem && !item.bundleId);
    setLineItems([...newBundleItems, ...customItems]);
  };

  const handleCategoryChange = (newCat) => {
    const catLower = newCat.toLowerCase();
    setProductCategory(catLower);
    if (docType === 'quotation') {
      setTerms(catLower === 'biometric' ? DEFAULT_TERMS_BIOMETRIC_QUOTATION : DEFAULT_TERMS_QUOTATION);
    }
    const catBundles = bundles.filter((bundle) => {
      const bundleCategory = (bundle.category || 'WAHRMS').toLowerCase();
      if (bundleCategory !== catLower) return false;
      return catLower !== 'biometric' || !isBiometricDeviceBundle(bundle);
    });
    const preferredBundle = catLower === 'biometric'
      ? catBundles.find((bundle) => (bundle.bundleCode || bundle.bundle_code) === 'bio_standard') || catBundles[0]
      : catBundles[0];
    if (preferredBundle) {
      replaceWithBundle(preferredBundle);
    } else {
      const fallback = catLower === 'biometric' ? FALLBACK_BIOMETRIC_BUNDLES[0] : FALLBACK_WAHRMS_BUNDLES[0];
      replaceWithBundle(fallback);
    }
  };

  const handleCompanyChange = (newCompanyId) => {
    const nextCompany = getCompanyById(newCompanyId);
    if (!nextCompany) return;
    setSelectedCompanyId(nextCompany.id);
    handleCategoryChange(nextCompany.productCategory || 'wahrms');
  };

  const handleClearBundle = () => {
    setSelectedBundles([]);
    setBundlePlans({});
    const customItems = lineItems.filter(item => !item.isBundleItem && !item.bundleId);
    if (customItems.length === 0) {
      setLineItems([{
        id: Date.now(),
        isBundleItem: false,
        bundleId: null,
        description: '',
        hsn: productCategory === 'biometric' ? '85437099' : '998314',
        qty: 1,
        rate: 0,
        gstRate: 0.18,
        discount: 0
      }]);
    } else {
      setLineItems(customItems);
    }
  };

  const handleAddLine = (preset = null) => {
    const newItem = preset ? {
      id: Date.now(),
      isBundleItem: false,
      bundleId: null,
      description: formatItemDescriptionForEditor(preset.description || preset.name || ''),
      hsn: preset.hsn || '998314',
      qty: preset.qty !== undefined ? preset.qty : 1,
      rate: preset.rate !== undefined ? preset.rate : 0,
      gstRate: preset.gstRate !== undefined ? preset.gstRate : 0.18,
      discount: 0
    } : {
      id: Date.now(),
      isBundleItem: false,
      bundleId: null,
      description: '',
      hsn: '998314',
      qty: 1,
      rate: 0,
      gstRate: 0.18,
      discount: 0
    };
    setLineItems(prev => [...prev, newItem]);
  };

  // Add-on cards are idempotent: clicking one that is already present leaves
  // the existing line untouched. Removal happens from the line's trash button.
  // The duplicate check runs inside the functional state update so rapid
  // clicks cannot create duplicate rows.
  const handleAddAddon = (addon) => {
    setLineItems(prev => {
      if (findAddonLineIndex(prev, addon.code) >= 0) return prev;

      // Recurring add-ons follow the subscription's duration and headcount.
      // Copy them from the bundle line so months are included immediately;
      // the fields stay editable on the add-on row.
      const bundleSource = addon.pricingType === ADDON_PRICING_TYPES.PER_EMPLOYEE
        ? prev.find((item) => item.isBundleDetail
            && toPositiveInteger(item.durationMonths) !== null
            && toPositiveInteger(item.onboardingCount) !== null)
        : null;
      const durationMonths = bundleSource?.durationMonths ?? '';
      const onboardingCount = bundleSource?.onboardingCount ?? '';
      const calculatedQty = calculateBundleQuantity(durationMonths, onboardingCount);

      const newItem = createAddonLineItem(addon, {
        id: Date.now() + prev.length,
        qty: calculatedQty ?? undefined,
        durationMonths,
        onboardingCount
      });
      if (newItem && calculatedQty !== null) {
        newItem.description = formatBundleDescription({
          baseDescription: newItem.name,
          durationMonths,
          onboardingCount,
          unitPrice: newItem.rate
        });
      }
      return newItem ? [...prev, newItem] : prev;
    });
  };

  const handleRemoveLine = (idx) => {
    const removingItem = lineItems[idx];
    const removingBundleId = normalizeBundleCodeValue(removingItem?.bundleId || removingItem?.bundle_id);
    const remainingItems = lineItems.filter((_, i) => i !== idx);
    setLineItems(remainingItems);
    if (removingBundleId) {
      const stillHasBundle = remainingItems.some(
        item => normalizeBundleCodeValue(item.bundleId || item.bundle_id) === removingBundleId
      );
      if (!stillHasBundle) {
        setSelectedBundles(prev => prev.filter(code => code !== removingBundleId));
        setBundlePlans(prev => {
          if (!(removingBundleId in prev)) return prev;
          const next = { ...prev };
          delete next[removingBundleId];
          return next;
        });
      }
    }
  };

  const handleLineChange = (idx, field, val) => {
    setLineItems(prev => {
      const next = [...prev];
      next[idx] = { ...next[idx], [field]: val };
      return next;
    });
  };

  const handleBundleDetailChange = (idx, field, rawValue) => {
    if ((field === 'durationMonths' || field === 'onboardingCount') && rawValue !== '' && !/^\d+$/.test(rawValue)) {
      return;
    }
    if (field === 'rate' && rawValue !== '' && !/^\d*\.?\d{0,2}$/.test(rawValue)) {
      return;
    }
    const editingItem = lineItems[idx];
    if (field === 'rate' && String(editingItem?.planCode || '').toLowerCase()) {
      const editingBundleId = normalizeBundleCodeValue(editingItem?.bundleId || editingItem?.bundle_id);
      if (editingBundleId) {
        setBundlePlans(prev => (prev[editingBundleId] === 'custom'
          ? prev
          : { ...prev, [editingBundleId]: 'custom' }));
      }
    }

    setLineItems(prev => {
      const next = [...prev];
      const current = next[idx];
      const updated = {
        ...current,
        [field]: field === 'rate' ? (rawValue === '' ? '' : Number(rawValue)) : rawValue
      };

      // Editing the plan rate records a negotiated Custom plan.
      if (field === 'rate' && String(current.planCode || '').toLowerCase()) {
        updated.planCode = 'custom';
        updated.planName = 'Custom';
        updated.planRate = null;
        updated.isCustomPlan = true;
      }

      // Quantity is derived only when duration or onboarding count changes.
      // Legacy saved quantities stay intact until one of those inputs is edited.
      if (field === 'durationMonths' || field === 'onboardingCount') {
        const calculatedQty = calculateBundleQuantity(updated.durationMonths, updated.onboardingCount);
        updated.qty = calculatedQty === null ? 0 : calculatedQty;
        updated.quantityMode = 'auto';
      }
      if (isUpsellMode && field === 'onboardingCount' && rawValue !== '') {
        setUpsellAddedLicences(String(rawValue));
      }

      if (updated.isBundleDetail) {
        updated.description = formatBundleDescription({
          baseDescription: updated.baseDescription,
          planName: updated.planName,
          durationMonths: updated.durationMonths,
          onboardingCount: updated.onboardingCount,
          unitPrice: updated.rate
        });
      } else if (isPerEmployeeAddon(updated)) {
        const hasDetails = toPositiveInteger(updated.durationMonths) !== null
          || toPositiveInteger(updated.onboardingCount) !== null;
        const addonTitle = String(
          updated.name || updated.baseDescription || updated.description || 'Add-on'
        ).split(/\r?\n/)[0].trim();
        updated.description = hasDetails
          ? formatBundleDescription({
              baseDescription: addonTitle,
              durationMonths: updated.durationMonths,
              onboardingCount: updated.onboardingCount,
              unitPrice: updated.rate
            })
          : addonTitle;
      }

      next[idx] = updated;
      return next;
    });
  };

  const [showDuplicateConflict, setShowDuplicateConflict] = useState(false);

  if (!isOpen) return null;

  const resolveUpsellAddedLicences = () => {
    const fromState = toPositiveInteger(upsellAddedLicences) || 0;
    if (fromState > 0) return fromState;
    return lineItems.reduce((max, item) => {
      if (!item?.isBundleDetail && !isPerEmployeeAddon(item)) return max;
      const count = toPositiveInteger(item.onboardingCount) || 0;
      return count > max ? count : max;
    }, 0);
  };

  const validateUpsellBeforeSave = () => {
    if (!isUpsellMode) return '';
    if (!resolvedUpsellCustomerId) {
      return 'An existing customer is required for an additional purchase.';
    }
    if (!resolvedUpsellParentId) {
      return resolvedUpsellContext?.baseDocumentError
        || 'A previous purchase document is required for an additional purchase.';
    }
    if (!resolveUpsellAddedLicences()) {
      return 'Enter the number of additional employee licences (greater than zero).';
    }
    return '';
  };

  const handleUpsellLicenceChange = (raw) => {
    if (raw !== '' && !/^\d+$/.test(raw)) return;
    setUpsellAddedLicences(raw);
    const count = toPositiveInteger(raw);
    if (count) {
      setLineItems(prev => applyUpsellLicenceCountToItems(prev, count));
    }
  };

  const buildDocPayload = (overrideAllowDuplicate = false, statusOverride = null) => {
    const payload = {
      doc_type: docType,
      selected_bundle: selectedBundles[0] || null,
      product_category: productCategory,
      source_quotation_id: initialData.sourceQuotationId || initialData.source_quotation_id || null,
      source_quotation_number: initialData.sourceQuotationNumber || initialData.source_quotation_number || null,
      allow_duplicate: Boolean(overrideAllowDuplicate || initialData.allowDuplicate || allowDuplicateIntent),
      lead_id: initialData.leadId ? Number(initialData.leadId) : null,
      customer_id: initialData.customerId ? Number(initialData.customerId) : null,
      customer_name: customerName.trim() || 'Valued Client',
      company_name: companyName.trim(),
      phone: phone.trim(),
      email: email.trim(),
      address: address.trim(),
      state,
      state_code: stateCode,
      gstin: gstin.trim(),
      company_id: selectedCompanyId,
      company: activeCompany,
      logo_ref: issuerLogoRef,
      issuer_gstin: issuerGstin || '',
      issuer_pan: issuerPan || '',
      document_prefix: issuerDocumentPrefix,
      tax_mode: taxMode,
      subtotal: calc.taxableAmount,
      cgst: calc.cgstTotal,
      sgst: calc.sgstTotal,
      igst: calc.igstTotal,
      tax_total: calc.taxTotal,
      round_off: calc.roundOff,
      grand_total: calc.grandTotal,
      line_items: lineItems,
      terms_and_conditions: docType === 'proforma' ? '' : terms,
      notes,
      prepared_by: preparedBy.trim(),
      status: statusOverride || 'issued',
      payment_status: 'unpaid'
    };
    if (isUpsellMode) {
      return {
        ...payload,
        doc_type: 'proforma',
        source_quotation_id: null,
        source_quotation_number: null,
        is_upsell: true,
        parent_quotation_id: resolvedUpsellParentId ? Number(resolvedUpsellParentId) : null,
        upsell_original_licences: (
          resolvedUpsellOriginalLicences !== null
          && resolvedUpsellOriginalLicences !== undefined
          && resolvedUpsellOriginalLicences !== ''
        )
          ? Number(resolvedUpsellOriginalLicences)
          : null,
        upsell_added_licences: resolveUpsellAddedLicences() || null,
        lead_id: resolvedUpsellLeadId ? Number(resolvedUpsellLeadId) : null,
        customer_id: resolvedUpsellCustomerId ? Number(resolvedUpsellCustomerId) : null,
        terms_and_conditions: ''
      };
    }
    return payload;
  };


  const handleOpenPdfPreview = () => {
    const payload = buildDocPayload();
    const docData = {
      ...payload,
      id: initialData?.id || initialData?.docId || null,
      docId: initialData?.id || initialData?.docId || null,
      docType,
      doc_type: docType,
      companyId: selectedCompanyId,
      company: activeCompany,
      number: isEditMode && (initialData.docNumber || initialData.number) 
        ? (initialData.docNumber || initialData.number)
        : `DRAFT-${docType.toUpperCase()}`,
      customerName,
      companyName,
      phone,
      email,
      address,
      state,
      stateCode,
      gstin,
      preparedBy: preparedBy.trim() || 'Authorized Signatory',
      taxMode,
      subtotal: calc.taxableAmount,
      cgst: calc.cgstTotal,
      sgst: calc.sgstTotal,
      igst: calc.igstTotal,
      roundOff: calc.roundOff,
      grandTotal: calc.grandTotal,
      lineItems,
      terms: docType === 'proforma' ? '' : terms,
      issueDateFormatted: new Date().toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' }),
      validTillFormatted: new Date(Date.now() + 7 * 86400000).toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' }),
      isDraftPreview: true
    };
    setPreviewDocData(docData);
    setShowPreviewModal(true);
  };

  const handleDownloadPdf = () => {
    // Open preview dialog first so user reviews before downloading
    handleOpenPdfPreview();
  };

  const handleSaveDraft = async () => {
    if (isReadOnly) {
      setError('Official Tax Invoices can only be modified by the Finance Team.');
      return;
    }
    if (docType !== 'quotation') {
      setError('Save Draft is available for quotations only.');
      return;
    }
    if (!customerName.trim() && !companyName.trim()) {
      setError('Please provide a Customer Name or Company Name.');
      return;
    }
    const planError = validateBundlePlanLines(lineItems);
    if (planError) {
      setError(planError);
      return;
    }
    try {
      setSaving(true);
      setError('');
      setShowDuplicateConflict(false);
      setPendingSaveStatus('draft');
      const payload = buildDocPayload(false, 'draft');
      const docId = activeDocId;

      let res;
      if (docId) {
        res = await API.put(`/integrations/waquote/documents/${docId}`, payload);
      } else {
        res = await API.post('/integrations/waquote/documents', payload);
      }

      if (res.data?.ok) {
        const savedDoc = res.data.document || {};
        const newDocId = savedDoc.rawId || savedDoc.id || docId || null;
        setSavedDocId(newDocId);
        setSuccessMsg(res.data.message || (docId ? 'Draft updated successfully!' : 'Draft saved successfully!'));

        if (onSuccess) {
          onSuccess({
            ...savedDoc,
            status: savedDoc.status || 'draft',
            docType: savedDoc.docType || docType
          });
        }

        setTimeout(() => {
          onClose();
        }, 1200);
      } else {
        setError(res.data?.message || res.data?.detail || 'Failed to save draft.');
      }
    } catch (err) {
      console.error('Failed to save draft:', err);
      if (err.response?.status === 409) {
        setError(err.response.data?.detail || 'An existing quotation already exists for this client.');
        setShowDuplicateConflict(true);
        setPendingSaveStatus('draft');
      } else {
        setError(err.response?.data?.detail || 'Failed to save draft.');
      }
    } finally {
      setSaving(false);
    }
  };

  const handleSaveAndIssue = async () => {
    if (isReadOnly) {
      setError('Official Tax Invoices can only be modified and issued by the Finance Team.');
      return;
    }
    if (docType === 'invoice' && !isFinance) {
      setError('Access Denied: Only Finance team members can create or issue Tax Invoices.');
      return;
    }
    if (!customerName.trim() && !companyName.trim()) {
      setError('Please provide a Customer Name or Company Name.');
      return;
    }
    const planError = validateBundlePlanLines(lineItems);
    if (planError) {
      setError(planError);
      return;
    }
    const upsellError = validateUpsellBeforeSave();
    if (upsellError) {
      setError(upsellError);
      return;
    }
    try {
      setSaving(true);
      setError('');
      setShowDuplicateConflict(false);
      setPendingSaveStatus('issued');
      const payload = buildDocPayload();
      const docId = activeDocId;

      let res;
      if (docId) {
        res = await API.put(`/integrations/waquote/documents/${docId}`, payload);
      } else {
        res = await API.post('/integrations/waquote/documents', payload);
      }

      if (res.data?.ok) {
        const issuedDoc = res.data.document || {};
        setSavedDocId(issuedDoc.rawId || issuedDoc.id || docId || null);
        setSuccessMsg(res.data.message || (docId ? 'Document updated successfully!' : 'Document generated successfully!'));
        const finalDocData = {
          ...payload,
          docType,
          doc_type: docType,
          companyId: selectedCompanyId,
          company: activeCompany,
          number: issuedDoc.number || initialData.docNumber || 'DOC',
          customerName,
          companyName,
          phone,
          email,
          address,
          state,
          stateCode,
          gstin,
          preparedBy: preparedBy.trim() || 'Authorized Signatory',
          taxMode,
          subtotal: calc.taxableAmount,
          cgst: calc.cgstTotal,
          sgst: calc.sgstTotal,
          igst: calc.igstTotal,
          roundOff: calc.roundOff,
          grandTotal: calc.grandTotal,
          lineItems,
          terms: docType === 'proforma' ? '' : terms,
          issueDateFormatted: new Date().toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' }),
          validTillFormatted: new Date(Date.now() + 7 * 86400000).toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' })
        };
        const pdfGenerators = await loadPdfGenerators();
        if (docType === 'proforma') {
          pdfGenerators.generateProformaPdf(finalDocData, true);
        } else if (docType === 'invoice') {
          pdfGenerators.generateTaxInvoicePdf(finalDocData, true);
        } else {
          pdfGenerators.generateQuotationPdf(finalDocData, true);
        }

        PingoPopupService.triggerStatusUpdate({
          module: docType === 'invoice' ? 'Tax Invoice' : (docType === 'proforma' ? 'Proforma Invoice' : 'Quotation'),
          status: 'ISSUED',
          reference: finalDocData.number || 'DOC',
          customMessage: `${docType === 'invoice' ? 'Tax Invoice' : (docType === 'proforma' ? 'Proforma Invoice' : 'Quotation')} ${finalDocData.number} issued successfully!`
        });

        if (onSuccess) {
          onSuccess(res.data.document, {
            // The Proforma Payment Details modal only opens when Sales actually
            // issues a new Proforma (new document or an existing draft). A
            // "Save & Update" of an already-issued document must not re-trigger it.
            justIssued: !docId || isExistingDraft,
            isNew: !docId
          });
        }

        setTimeout(() => {
          onClose();
        }, 1400);
      }
    } catch (err) {
      console.error('Failed to save document:', err);
      if (err.response?.status === 409) {
        setError(err.response.data?.detail || 'An existing quotation already exists for this lead.');
        setShowDuplicateConflict(true);
        setPendingSaveStatus('issued');
      } else {
        setError(err.response?.data?.detail || (isEditMode ? 'Failed to update document.' : 'Failed to save and issue document.'));
      }
    } finally {
      setSaving(false);
    }
  };

  const handleForceCreateNew = async () => {
    setAllowDuplicateIntent(true);
    setShowDuplicateConflict(false);
    setError('');
    const planError = validateBundlePlanLines(lineItems);
    if (planError) {
      setError(planError);
      return;
    }
    const upsellError = validateUpsellBeforeSave();
    if (upsellError) {
      setError(upsellError);
      return;
    }
    const targetStatus = pendingSaveStatus === 'draft' ? 'draft' : 'issued';
    try {
      setSaving(true);
      const payload = buildDocPayload(true, targetStatus);
      const res = await API.post('/integrations/waquote/documents', payload);
      if (res.data?.ok) {
        const savedDoc = res.data.document || {};
        setSavedDocId(savedDoc.rawId || savedDoc.id || null);
        setSuccessMsg(
          res.data.message
            || (targetStatus === 'draft' ? 'New draft revision saved successfully!' : 'New quotation revision created successfully!')
        );
        const finalDocData = {
          ...payload,
          docType,
          companyId: selectedCompanyId,
          company: activeCompany,
          number: savedDoc.number || 'DOC',
          customerName,
          companyName,
          phone,
          email,
          address,
          state,
          stateCode,
          gstin,
          preparedBy: preparedBy.trim() || 'Authorized Signatory',
          taxMode,
          subtotal: calc.taxableAmount,
          cgst: calc.cgstTotal,
          sgst: calc.sgstTotal,
          igst: calc.igstTotal,
          roundOff: calc.roundOff,
          grandTotal: calc.grandTotal,
          lineItems,
          terms: docType === 'proforma' ? '' : terms
        };
        if (targetStatus === 'issued') {
          const { generateQuotationPdf } = await loadPdfGenerators();
          generateQuotationPdf(finalDocData, true);
        }
        if (onSuccess) {
          onSuccess({
            ...savedDoc,
            status: savedDoc.status || targetStatus,
            docType: savedDoc.docType || docType
          });
        }
        setTimeout(() => onClose(), targetStatus === 'draft' ? 1200 : 1400);
      } else {
        setError(res.data?.message || res.data?.detail || 'Failed to save new quotation revision.');
      }
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to save new quotation revision.');
    } finally {
      setSaving(false);
    }
  };


  const upsellAddedCount = isUpsellMode ? resolveUpsellAddedLicences() : 0;
  const upsellOriginalCount = Number(
    upsellSummary.originalEmployeeCount ?? resolvedUpsellOriginalLicences ?? 0
  ) || 0;
  const upsellHistoricalAdditional = Number(upsellSummary.additionalEmployeeCount || 0) || 0;
  const previousUpsellAdded = Number(
    initialData.upsellAddedLicences ?? initialData.upsell_added_licences ?? 0
  ) || 0;
  const upsellProjectedAdditional = Math.max(
    0,
    upsellHistoricalAdditional - (isEditMode ? previousUpsellAdded : 0) + upsellAddedCount
  );
  const upsellProjectedTotal = upsellOriginalCount + upsellProjectedAdditional;
  const formatUpsellMoney = (value) => (
    `₹${Number(value || 0).toLocaleString('en-IN', { maximumFractionDigits: 2 })}`
  );

  return (
    <div className="quote-modal-overlay">
      <div className="quote-modal-container">
        {/* Header */}
        <div className="quote-modal-header">
          <div className="quote-modal-header-left">
            <div style={{
              background: 'rgba(255, 255, 255, 0.2)',
              borderRadius: '10px',
              padding: '2px 6px',
              display: 'flex',
              alignItems: 'flex-end',
              justifyContent: 'center'
            }}>
              <PingoMascot
                pose={docType === 'tax_invoice' || docType === 'proforma' ? 'celebrate' : 'point-right'}
                height={42}
                withShadow={false}
              />
            </div>
            <div>
              <h3>
                {isUpsellMode
                  ? (isEditMode ? 'Edit Additional Purchase Proforma' : 'Additional Purchase — Proforma Invoice')
                  : (isEditMode ? `Edit ${docType.toUpperCase()}` : 'Billing & Quotation Studio')}
              </h3>
              <div style={{ fontSize: '0.78rem', color: 'rgba(255,255,255,0.85)' }}>
                {isUpsellMode
                  ? (
                    upsellBaseNumber
                      ? `Linked to original purchase #${upsellBaseNumber} • Same customer account`
                      : `Additional employee licences for customer account${resolvedUpsellCustomerId ? ` #${resolvedUpsellCustomerId}` : ''}`
                  )
                  : (isEditMode
                    ? (initialData.docNumber ? `Document #${initialData.docNumber}` : 'Updating existing document')
                    : `${activeCompany.legalName} • GSTIN: ${activeCompany.gstin}`)}
              </div>
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
            <div className="quote-type-toggle">
              {isUpsellMode ? (
                <button
                  type="button"
                  className="quote-type-btn active"
                  disabled
                  title="Additional purchases are issued as a Proforma Invoice"
                  style={{ opacity: 0.95, cursor: 'default' }}
                >
                  Proforma Invoice (Additional Purchase)
                </button>
              ) : (
                <>
                  <button 
                    type="button" 
                    onClick={() => handleTypeChange('quotation')}
                    className={`quote-type-btn ${docType === 'quotation' ? 'active' : ''}`}
                    disabled={isReadOnly}
                  >
                    Quotation
                  </button>
                  <button 
                    type="button" 
                    onClick={() => handleTypeChange('proforma')}
                    className={`quote-type-btn ${docType === 'proforma' ? 'active' : ''}`}
                    disabled={isReadOnly}
                  >
                    Proforma Invoice
                  </button>
                  {isFinance ? (
                    <button 
                      type="button" 
                      onClick={() => handleTypeChange('invoice')}
                      className={`quote-type-btn ${docType === 'invoice' ? 'active' : ''}`}
                    >
                      Tax Invoice
                    </button>
                  ) : (
                    docType === 'invoice' && (
                      <button 
                        type="button" 
                        className="quote-type-btn active"
                        disabled
                        title="Tax Invoices are issued exclusively by Finance"
                        style={{ opacity: 0.9, cursor: 'default' }}
                      >
                        Tax Invoice (View Only)
                      </button>
                    )
                  )}
                </>
              )}
            </div>
            <button 
              type="button" 
              onClick={onClose} 
              style={{ background: 'none', border: 'none', color: '#fff', cursor: 'pointer' }}
            >
              <X size={22} />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="quote-modal-body">
          {/* Read-Only Banner for non-Finance users viewing issued Tax Invoice */}
          {isReadOnly && (
            <div style={{
              background: '#eff6ff',
              border: '1px solid #bfdbfe',
              color: '#1e40af',
              padding: '12px 16px',
              borderRadius: '8px',
              marginBottom: '16px',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              fontSize: '0.86rem',
              fontWeight: 600
            }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <AlertCircle size={18} className="text-blue-600" />
                <span>Official Statutory Tax Invoice (Issued by Finance Team) &mdash; View Mode</span>
              </div>
              <span style={{ fontSize: '0.75rem', background: '#dbeafe', padding: '3px 8px', borderRadius: '6px' }}>
                View & Download Only
              </span>
            </div>
          )}

          {error && (
            <div style={{
              background: '#fef2f2',
              border: '1px solid #fecaca',
              color: '#b91c1c',
              padding: '12px 14px',
              borderRadius: '8px',
              marginBottom: '16px',
              display: 'flex',
              flexDirection: 'column',
              gap: '8px',
              fontSize: '0.86rem'
            }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <AlertCircle size={16} /> <span>{error}</span>
              </div>
              {showDuplicateConflict && (
                <div style={{ marginTop: '4px', display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    onClick={handleForceCreateNew}
                    className="btn btn-primary"
                    style={{ fontSize: '0.78rem', padding: '5px 12px', backgroundColor: '#dc2626', borderColor: '#b91c1c' }}
                  >
                    Confirm & Create New Revision Anyway
                  </button>
                  <button
                    type="button"
                    onClick={() => { setShowDuplicateConflict(false); setError(''); }}
                    className="btn btn-outline"
                    style={{ fontSize: '0.78rem', padding: '5px 10px' }}
                  >
                    Cancel
                  </button>
                </div>
              )}
            </div>
          )}

          {successMsg && (
            <div style={{ background: '#f0fdf4', border: '1px solid #bbf7d0', color: '#15803d', padding: '10px 14px', borderRadius: '8px', marginBottom: '16px', display: 'flex', alignItems: 'center', gap: '8px', fontSize: '0.86rem' }}>
              <Check size={16} /> {successMsg}
            </div>
          )}

          {/* Section 0: Company of Record (Issuer) — WAHRMS vs CHN TECH */}
          <div style={{
            background: '#f8fafc',
            border: '1px solid #e2e8f0',
            borderRadius: '12px',
            padding: '16px 18px',
            marginBottom: '20px'
          }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
              <label style={{ fontSize: '0.8rem', fontWeight: 800, color: '#334155', textTransform: 'uppercase', letterSpacing: '0.04em', display: 'flex', alignItems: 'center', gap: '6px' }}>
                <Building2 size={16} style={{ color: '#dc2626' }} /> COMPANY OF RECORD (ISSUER)
              </label>
              <span style={{ fontSize: '0.75rem', color: '#64748b', fontWeight: 600 }}>
                2 Quote Types / Companies Available
              </span>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap' }}>
              {/* Real Company Logo Thumbnail Matching Selected Quote Type */}
              <div style={{
                height: '42px',
                minWidth: '95px',
                padding: '4px 8px',
                backgroundColor: '#ffffff',
                border: '1px solid #cbd5e1',
                borderRadius: '8px',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                boxShadow: '0 1px 2px rgba(0,0,0,0.04)',
                overflow: 'hidden'
              }}>
                {issuerLogo ? (
                  <img
                    src={issuerLogo}
                    alt={`${activeCompany.shortName} Logo`}
                    style={{ maxHeight: '34px', maxWidth: '88px', width: 'auto', height: 'auto', objectFit: 'contain' }}
                  />
                ) : (
                  <span style={{ fontSize: '0.78rem', fontWeight: 800, color: '#334155' }}>
                    {activeCompany.brandBadge || activeCompany.shortName}
                  </span>
                )}
              </div>

              {/* Company Selector Dropdown */}
              <select
                value={selectedCompanyId}
                onChange={(e) => handleCompanyChange(e.target.value)}
                style={{
                  flex: 1,
                  minWidth: 'min(100%, 280px)',
                  padding: '9px 12px',
                  fontSize: '0.86rem',
                  fontWeight: 700,
                  color: '#0f172a',
                  backgroundColor: '#ffffff',
                  border: '1.5px solid #cbd5e1',
                  borderRadius: '8px',
                  cursor: 'pointer',
                  outline: 'none'
                }}
              >
                {COMPANIES.map(c => (
                  <option key={c.id} value={c.id}>
                    {c.displayName}
                  </option>
                ))}
              </select>
            </div>

            <div style={{ marginTop: '8px', display: 'flex', gap: '14px', flexWrap: 'wrap', fontSize: '0.76rem', color: '#64748b' }}>
              <span>GSTIN: <strong style={{ color: '#0f172a', fontFamily: 'monospace' }}>{issuerGstin}</strong></span>
              <span>PAN: <strong style={{ color: '#0f172a', fontFamily: 'monospace' }}>{issuerPan}</strong></span>
              <span>Prefix: <strong style={{ color: '#0f172a' }}>{issuerDocumentPrefix}/ ({activeCompany.shortName})</strong></span>
              <span>Category: <strong style={{ color: '#0f766e' }}>{activeCompany.productCategory === 'biometric' ? 'Biometric & Hardware' : 'WAHRMS Software'}</strong></span>
            </div>
          </div>

          {/* Upsell: existing customer purchase summary + licence input */}
          {isUpsellMode && (
            <div className="quote-upsell-panel">
              <div className="quote-upsell-head">
                <div>
                  <h4 className="quote-upsell-title">
                    <Sparkles size={16} /> Existing Customer — Additional Purchase
                  </h4>
                  <p className="quote-upsell-subtitle">
                    Separate Proforma Invoice linked to the same customer. Original invoices and payments remain untouched.
                  </p>
                </div>
                {upsellBaseNumber && (
                  <span className="quote-upsell-parent-badge">Original: #{upsellBaseNumber}</span>
                )}
              </div>

              {resolvedUpsellContext?.baseDocumentError && (
                <div className="quote-upsell-warning">
                  <AlertCircle size={15} /> {resolvedUpsellContext.baseDocumentError}
                </div>
              )}

              <div className="quote-upsell-licence-row">
                <div className="quote-field quote-upsell-licence-field">
                  <label htmlFor="upsell-added-licences">Additional Employee Licences *</label>
                  <input
                    id="upsell-added-licences"
                    type="number"
                    min="1"
                    step="1"
                    inputMode="numeric"
                    value={upsellAddedLicences}
                    onChange={(e) => handleUpsellLicenceChange(e.target.value)}
                    placeholder="e.g. 10"
                  />
                </div>
                <div className="quote-upsell-licence-note">
                  Pricing and duration are inherited from the original purchase. Active employee licences update only after Finance confirms the additional payment.
                </div>
              </div>

              <div className="quote-upsell-metrics">
                <div className="quote-upsell-metric">
                  <span>Original Employees</span>
                  <strong>{upsellOriginalCount}</strong>
                </div>
                <div className="quote-upsell-metric quote-upsell-metric-highlight">
                  <span>Additional Employees</span>
                  <strong>{upsellAddedCount || '—'}</strong>
                </div>
                <div className="quote-upsell-metric">
                  <span>Total Purchased Employees</span>
                  <strong>{upsellProjectedTotal}</strong>
                </div>
                <div className="quote-upsell-metric">
                  <span>Active Employee Licences</span>
                  <strong>{upsellSummary.activeEmployeeLicences ?? '—'}</strong>
                </div>
                <div className="quote-upsell-metric">
                  <span>Total Purchase Value</span>
                  <strong>{formatUpsellMoney(upsellSummary.totalPurchaseValue)}</strong>
                </div>
                <div className="quote-upsell-metric">
                  <span>Total Paid Amount</span>
                  <strong>{formatUpsellMoney(upsellSummary.totalPaidAmount)}</strong>
                </div>
                <div className="quote-upsell-metric quote-upsell-metric-due">
                  <span>Outstanding Balance</span>
                  <strong>{formatUpsellMoney(upsellSummary.outstandingBalance)}</strong>
                </div>
              </div>
            </div>
          )}

          {/* Section 1: Customer Details */}
          <div className="quote-section">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '14px', flexWrap: 'wrap', gap: '8px' }}>
              <h4 className="quote-section-title" style={{ margin: 0 }}>
                <User size={16} /> Customer & Billing Information
              </h4>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                {initialData.leadId && (
                  <span style={{ fontSize: '0.72rem', backgroundColor: '#e0e7ff', color: '#4338ca', padding: '3px 9px', borderRadius: '12px', fontWeight: '700', border: '1px solid #c7d2fe' }}>
                    CRM Lead #{initialData.leadId}
                  </span>
                )}
                {initialData.customerId && (
                  <span style={{ fontSize: '0.72rem', backgroundColor: '#dcfce7', color: '#15803d', padding: '3px 9px', borderRadius: '12px', fontWeight: '700', border: '1px solid #bbf7d0' }}>
                    Customer #{initialData.customerId}
                  </span>
                )}
              </div>
            </div>
            <div className="quote-form-grid">
              <div className="quote-field">
                <label>Contact Person *</label>
                <input 
                  type="text" 
                  value={customerName} 
                  onChange={(e) => setCustomerName(e.target.value)} 
                  placeholder="e.g. Rajesh Kumar" 
                />
              </div>
              <div className="quote-field">
                <label>Company / Organization</label>
                <input 
                  type="text" 
                  value={companyName} 
                  onChange={(e) => setCompanyName(e.target.value)} 
                  placeholder="e.g. Acme Tech Solutions" 
                />
              </div>
              <div className="quote-field">
                <label>Phone Number</label>
                <input 
                  type="text" 
                  value={phone} 
                  onChange={(e) => setPhone(e.target.value)} 
                  placeholder="e.g. 98844 50030" 
                />
              </div>
              <div className="quote-field">
                <label>Email Address</label>
                <input 
                  type="email" 
                  value={email} 
                  onChange={(e) => setEmail(e.target.value)} 
                  placeholder="e.g. client@example.com" 
                />
              </div>
              <div className="quote-field quote-field-wide">
                <label>Billing Address</label>
                <input 
                  type="text" 
                  value={address} 
                  onChange={(e) => setAddress(e.target.value)} 
                  placeholder="Street address, locality, city" 
                />
              </div>
              <div className="quote-field">
                <label>State & Code ({stateCode})</label>
                <select value={state} onChange={(e) => setState(e.target.value)}>
                  {INDIAN_STATES.map(s => (
                    <option key={s.code} value={s.name}>
                      {s.name} ({s.code}) {s.code === '33' ? '• Intra-State (CGST+SGST)' : '• Inter-State (IGST)'}
                    </option>
                  ))}
                </select>
              </div>
              <div className="quote-field">
                <label>Customer GSTIN</label>
                <input 
                  type="text" 
                  value={gstin} 
                  onChange={(e) => setGstin(e.target.value.toUpperCase())} 
                  placeholder="e.g. 33AAAAA0000A1Z5" 
                />
              </div>
              <div className="quote-field">
                <label>Prepared By (Staff / Rep Name)</label>
                <input 
                  type="text" 
                  value={preparedBy} 
                  onChange={(e) => setPreparedBy(e.target.value)} 
                  placeholder="e.g. Ketziaya or Your Name" 
                />
              </div>
            </div>
          </div>

          {/* Section 2: Product & Package Selection */}
          <div className="quote-section wahrms-bundle-section">
            <div className="wahrms-bundle-header">
              <div>
                <h4 className="quote-section-title" style={{ margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <Layers size={17} style={{ color: '#0f766e' }} /> {productCategory === 'biometric' ? 'Biometric Hardware Packages' : 'Product & Package Selection'}
                </h4>
                <p className="wahrms-bundle-subtitle">
                  {productCategory === 'biometric'
                    ? 'Choose one or more ready-made packages or device models from the 2026 dealer price list.'
                    : 'Select one or more packages, then choose Pro, Business, or Custom for each. Subscription prices are per employee, per month.'}
                </p>
              </div>
              {selectedBundles.length > 0 && (
                <button
                  type="button"
                  onClick={handleClearBundle}
                  className="wahrms-clear-bundle-btn"
                  title="Deselect packages and preserve custom items"
                >
                  <X size={13} /> Clear Packages ({selectedBundles.length})
                </button>
              )}
            </div>

            {bundlesError && (
              <div className="wahrms-bundle-alert">
                <AlertCircle size={15} />
                <span>{bundlesError}</span>
              </div>
            )}

            <div className="wahrms-bundle-cards-grid">
              {bundles
                .filter(b => {
                  const bCat = (b.category || 'WAHRMS').toLowerCase();
                  if (productCategory === 'biometric') {
                    return bCat === 'biometric' && !isBiometricDeviceBundle(b);
                  }
                  return WAHRMS_PACKAGE_CODES.includes(b.bundleCode || b.bundle_code);
                })
                .sort((a, b) => {
                  const order = productCategory === 'biometric'
                    ? ['bio_standard', 'bio_atm', 'bio_enterprise']
                    : WAHRMS_PACKAGE_CODES;
                  const codeA = a.bundleCode || a.bundle_code;
                  const codeB = b.bundleCode || b.bundle_code;
                  return order.indexOf(codeA) - order.indexOf(codeB);
                })
                .map((bundle) => {
                  const bCode = bundle.bundleCode || bundle.bundle_code;
                  const isSelected = selectedBundles.includes(bCode);
                  const plans = getBundlePlans(bundle);
                  const activePlanCode = isSelected
                    ? (bundlePlans[bCode] || getDefaultPlanCode(plans))
                    : '';
                  const activePlan = isSelected ? getPlanByCode(plans, activePlanCode) : null;

                  return (
                    <div
                      key={bCode}
                      className={`wahrms-bundle-card ${isSelected ? 'selected' : ''}`}
                      data-bundle-code={bCode}
                      onClick={(e) => {
                        if (e.target.closest('.wahrms-plan-options')) return;
                        handleSelectBundle(bundle);
                      }}
                      role="button"
                      tabIndex={0}
                      onKeyDown={(e) => {
                        if (e.target !== e.currentTarget) return;
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          handleSelectBundle(bundle);
                        }
                      }}
                    >
                      {bundle.badge && (
                        <div className="wahrms-bundle-badge">
                          {bundle.badge}
                        </div>
                      )}

                      <div className="wahrms-bundle-card-top">
                        <div className="wahrms-bundle-card-header">
                          <h5 className="wahrms-bundle-title">{bundle.name}</h5>
                          <div className={`wahrms-bundle-check-indicator ${isSelected ? 'checked' : ''}`}>
                            {isSelected ? (
                              <Check size={14} strokeWidth={3} />
                            ) : (
                              <span className="wahrms-check-dot" />
                            )}
                          </div>
                        </div>
                        {bundle.description && (
                          <p className="wahrms-bundle-tagline">{bundle.description}</p>
                        )}
                      </div>

                      <div className="wahrms-bundle-features">
                        {(bundle.features || []).map((feat, fIdx) => (
                          <div key={fIdx} className="wahrms-bundle-feature-item">
                            <Check size={13} className="wahrms-feature-check" />
                            <span>{feat}</span>
                          </div>
                        ))}
                      </div>

                      {plans.length > 0 && (
                        <div
                          className="wahrms-plan-options"
                          onClick={(e) => e.stopPropagation()}
                          onKeyDown={(e) => e.stopPropagation()}
                        >
                          <div className="wahrms-plan-options-label">Choose a plan</div>
                          <div className="wahrms-plan-option-grid">
                            {plans.map((plan) => {
                              const planActive = isSelected && activePlan?.code === plan.code;
                              return (
                                <button
                                  key={plan.code}
                                  type="button"
                                  className={`wahrms-plan-option ${planActive ? 'active' : ''} ${plan.isCustom ? 'custom' : ''}`}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleSelectPlan(bundle, plan.code);
                                  }}
                                  aria-pressed={planActive}
                                  title={plan.isCustom
                                    ? 'Enter a negotiated per-employee rate'
                                    : `${plan.name} plan at ₹${plan.rate} per employee`}
                                >
                                  <span className="wahrms-plan-name">{plan.name}</span>
                                  <span className="wahrms-plan-price">
                                    {plan.isCustom ? 'Custom Pricing' : `₹${plan.rate}/employee`}
                                  </span>
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      )}

                      <div className="wahrms-bundle-card-footer">
                        <div className={`wahrms-select-pill ${isSelected ? 'active' : ''}`}>
                          {isSelected ? (
                            <>
                              <Check size={13} strokeWidth={3} />
                              {activePlan ? `${activePlan.name} Plan Active` : 'Active Package'}
                            </>
                          ) : (
                            'Select Package'
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })}
            </div>

            {productCategory === 'biometric' && (
              <div className="bio-device-catalog">
                <div className="bio-device-catalog-header">
                  <div>
                    <div className="bio-device-catalog-title">Biometric Device Models</div>
                    <div className="bio-device-catalog-subtitle">
                      Dealer Price List 2026 • GST 18% extra. Select a model, then add installation or cloud sync below.
                    </div>
                  </div>
                  <span className="bio-device-count">{BIOMETRIC_DEVICES.length} models</span>
                </div>

                <div className="bio-device-group-tabs">
                  <button
                    type="button"
                    className={`bio-device-group-tab ${biometricDeviceGroup === 'all' ? 'active' : ''}`}
                    onClick={() => setBiometricDeviceGroup('all')}
                  >
                    All ({BIOMETRIC_DEVICES.length})
                  </button>
                  {BIOMETRIC_DEVICE_GROUPS.map((group) => {
                    const count = BIOMETRIC_DEVICES.filter((device) => device.group === group.code).length;
                    return (
                      <button
                        key={group.code}
                        type="button"
                        className={`bio-device-group-tab ${biometricDeviceGroup === group.code ? 'active' : ''}`}
                        onClick={() => setBiometricDeviceGroup(group.code)}
                      >
                        {group.name} ({count})
                      </button>
                    );
                  })}
                </div>

                <div className="bio-device-grid">
                  {visibleBiometricDevices.map(({ bundle, rate, ...device }) => {
                    const deviceCode = bundle.bundleCode || bundle.bundle_code;
                    const isSelected = selectedBundles.includes(deviceCode);
                    return (
                      <button
                        key={deviceCode}
                        type="button"
                        className={`bio-device-card ${isSelected ? 'selected' : ''}`}
                        onClick={() => handleSelectBundle(bundle)}
                        aria-pressed={isSelected}
                        title={`Select ${device.name} at ₹${Number(rate).toLocaleString('en-IN')} + 18% GST`}
                      >
                        <div className="bio-device-card-top">
                          <span className="bio-device-name">{device.name}</span>
                          {isSelected ? (
                            <Check size={14} strokeWidth={3} />
                          ) : (
                            <span className="bio-device-radio" />
                          )}
                        </div>
                        <div className="bio-device-specs">
                          <span>{device.features.join(' + ')}</span>
                          <span>{device.connectivity}</span>
                        </div>
                        <div className="bio-device-price">
                          ₹{Number(rate).toLocaleString('en-IN')}
                          <span>+18% GST</span>
                        </div>
                      </button>
                    );
                  })}
                </div>

                <div className="bio-device-note">
                  Prices shown are dealer prices. GST is added at 18% on the quotation.
                </div>
              </div>
            )}
          </div>

          {/* Section 3: Line Items */}

          <div className="quote-section">
            <div className="quote-line-items-header">
              <h4 className="quote-section-title" style={{ margin: 0 }}>
                <CreditCard size={16} /> Line Items & Pricing
              </h4>
            </div>

            {productCategory === 'biometric' ? (
              <div className="quote-addon-picker">
                <div className="quote-addon-picker-header">
                  <div>
                    <div className="quote-addon-picker-title">Add-On Products</div>
                    <div className="quote-addon-picker-hint">Click an add-on to add or remove its line item.</div>
                  </div>
                </div>
                <div className="quote-addon-options">
                  {BIOMETRIC_ADD_ON_SERVICES.map((addon) => (
                    <button
                      key={addon.name}
                      type="button"
                      onClick={() => handleAddLine(addon)}
                      className="quote-addon-option"
                      title={`Add ${addon.name} to line items`}
                    >
                      <span className="quote-addon-option-name">+ {addon.name}</span>
                      <span className="quote-addon-option-price">
                        ₹{Number(addon.rate || 0).toLocaleString('en-IN')}
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              <div className="quote-addon-picker">
                <div className="quote-addon-picker-header">
                  <div>
                    <div className="quote-addon-picker-title">Add-On Products</div>
                    <div className="quote-addon-picker-hint">Click an add-on to add it. Recurring add-ons use duration × onboardings; one-time setup uses device quantity.</div>
                  </div>
                </div>

                <div className="quote-addon-group">
                  <div className="quote-addon-group-label">Recurring · Per Employee / Month</div>
                  <div className="quote-addon-options">
                    {PER_EMPLOYEE_ADDONS.map((addon) => {
                      const isSelected = selectedAddonCodes.has(addon.code);
                      return (
                        <button
                          key={addon.code}
                          type="button"
                          onClick={() => handleAddAddon(addon)}
                          className={`quote-addon-option ${isSelected ? 'selected' : ''}`}
                          aria-pressed={isSelected}
                          data-addon-code={addon.code}
                          title={isSelected ? `${addon.name} is already added` : `Add ${addon.name} at ₹${addon.rate} per ${addon.billingUnit} per month`}
                        >
                          <span className="quote-addon-option-name">
                            {isSelected ? <Check size={12} strokeWidth={3} /> : null}
                            {addon.name}
                          </span>
                          <span className="quote-addon-option-price">
                            ₹{addon.rate.toLocaleString('en-IN')} / {addon.billingUnit} / month
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="quote-addon-group one-time">
                  <div className="quote-addon-group-label">One-Time Setup</div>
                  <div className="quote-addon-options">
                    {ONE_TIME_ADDONS.map((addon) => {
                      const isSelected = selectedAddonCodes.has(addon.code);
                      return (
                        <button
                          key={addon.code}
                          type="button"
                          onClick={() => handleAddAddon(addon)}
                          className={`quote-addon-option one-time ${isSelected ? 'selected' : ''}`}
                          aria-pressed={isSelected}
                          data-addon-code={addon.code}
                          title={isSelected ? `${addon.name} is already added` : `Add ${addon.name} at ₹${addon.rate} per device`}
                        >
                          <span className="quote-addon-option-name">
                            {isSelected ? <Check size={12} strokeWidth={3} /> : null}
                            {addon.name}
                          </span>
                          <span className="quote-addon-option-price">
                            ₹{addon.rate.toLocaleString('en-IN')} / {addon.billingUnit} · one-time
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              </div>
            )}

            <div className="quote-items-table-wrap">
              <table className="quote-items-table">
                <thead>
                  <tr>
                    <th style={{ width: '34%' }}>Item Description</th>
                    <th style={{ width: '11%' }}>HSN/SAC</th>
                    <th style={{ width: '9%' }}>Qty</th>
                    <th style={{ width: '12%' }}>Unit Rate (₹)</th>
                    <th style={{ width: '10%' }}>GST %</th>
                    <th style={{ width: '12%', textAlign: 'right' }}>Total (₹)</th>
                    <th className="quote-items-action-col" aria-label="Actions"></th>
                  </tr>
                </thead>
                <tbody>
                  {lineItems.length === 0 && (
                    <tr>
                      <td colSpan={7} style={{ textAlign: 'center', color: '#64748b', padding: '18px 12px', fontSize: '0.82rem' }}>
                        No line items yet. Click &ldquo;Add Line Item&rdquo; to add one.
                      </td>
                    </tr>
                  )}
                  {lineItems.map((item, idx) => {
                    const lineTot = Math.max(0, (Number(item.qty ?? 0) * Number(item.rate || 0) - Number(item.discount || 0)) * (1 + Number(item.gstRate || 0.18)));
                    const isBundleDetail = Boolean(item.isBundleDetail);
                    const isRecurringAddon = isPerEmployeeAddon(item);
                    const hasStructuredDetails = isBundleDetail || isRecurringAddon;
                    const calculatedQty = hasStructuredDetails
                      ? calculateBundleQuantity(item.durationMonths, item.onboardingCount)
                      : null;
                    const durationInvalid = hasStructuredDetails
                      && item.durationMonths !== '' && item.durationMonths !== null && item.durationMonths !== undefined
                      && toPositiveInteger(item.durationMonths) === null;
                    const onboardingInvalid = hasStructuredDetails
                      && item.onboardingCount !== '' && item.onboardingCount !== null && item.onboardingCount !== undefined
                      && toPositiveInteger(item.onboardingCount) === null;
                    const unitPriceInvalid = hasStructuredDetails
                      && item.rate !== '' && item.rate !== null && item.rate !== undefined
                      && toNonNegativeNumber(item.rate) === null;
                    const showQuantityEquation = hasStructuredDetails
                      && calculatedQty !== null
                      && item.quantityMode === 'auto';

                    return (
                      <tr
                        key={item.id || idx}
                        className={item.isAddon ? 'quote-addon-line' : undefined}
                        data-addon-code={item.addonCode || undefined}
                      >
                        <td>
                          {item.isBundleItem && (
                            <div style={{ marginBottom: '5px' }}>
                              <span className="bundle-item-indicator" title="Included in selected package">
                                <CheckCircle2 size={11} /> Bundle Module
                              </span>
                            </div>
                          )}
                          {hasStructuredDetails ? (
                            <div className="bundle-detail-editor">
                              <div className="bundle-detail-title">
                                {isBundleDetail
                                  ? (item.baseDescription || item.name || 'Bundle subscription')
                                  : (item.name || item.baseDescription || 'Add-on')}
                              </div>
                              <div className="bundle-detail-fields">
                                <label className="bundle-detail-field">
                                  <span>Duration (Months)</span>
                                  <input
                                    type="number"
                                    min="1"
                                    step="1"
                                    inputMode="numeric"
                                    value={item.durationMonths ?? ''}
                                    onChange={(e) => handleBundleDetailChange(idx, 'durationMonths', e.target.value)}
                                    placeholder="Enter duration"
                                    aria-label="Duration in months"
                                  />
                                </label>
                                <label className="bundle-detail-field">
                                  <span>Number of Onboardings</span>
                                  <input
                                    type="number"
                                    min="1"
                                    step="1"
                                    inputMode="numeric"
                                    value={item.onboardingCount ?? ''}
                                    onChange={(e) => handleBundleDetailChange(idx, 'onboardingCount', e.target.value)}
                                    placeholder="Enter onboardings"
                                    aria-label="Number of onboardings"
                                  />
                                </label>
                                <label className="bundle-detail-field">
                                  <span>Unit Price (₹)</span>
                                  <input
                                    type="number"
                                    min="0"
                                    step="0.01"
                                    inputMode="decimal"
                                    value={item.rate ?? ''}
                                    onChange={(e) => handleBundleDetailChange(idx, 'rate', e.target.value)}
                                    placeholder="Enter unit price"
                                    aria-label="Unit price in rupees"
                                  />
                                </label>
                              </div>
                              {(durationInvalid || onboardingInvalid || unitPriceInvalid) && (
                                <div className="bundle-detail-error">
                                  Enter valid values. Duration and onboardings must be whole numbers greater than zero; unit price cannot be negative.
                                </div>
                              )}
                              <div className="bundle-detail-hint">
                                {showQuantityEquation
                                  ? `${toPositiveInteger(item.durationMonths)} × ${toPositiveInteger(item.onboardingCount)} = ${calculatedQty.toLocaleString('en-IN')} units`
                                  : 'Quantity updates automatically when duration and onboardings are entered.'}
                              </div>
                            </div>
                          ) : item.isAddon ? (
                            <div className="quote-addon-line-title">
                              {item.description || item.name || 'Add-on'}
                            </div>
                          ) : (
                            <textarea
                              rows={4}
                              value={item.description}
                              onChange={(e) => handleLineChange(idx, 'description', e.target.value)}
                              placeholder="Item / Description"
                              style={{
                                width: '100%',
                                minHeight: '78px',
                                padding: '8px 10px',
                                fontSize: '0.84rem',
                                borderRadius: '6px',
                                border: '1px solid #cbd5e1',
                                lineHeight: '1.45',
                                resize: 'vertical',
                                whiteSpace: 'pre-wrap'
                              }}
                            />
                          )}
                        </td>
                        <td>
                          <input 
                            type="text" 
                            value={item.hsn} 
                            onChange={(e) => handleLineChange(idx, 'hsn', e.target.value)} 
                            readOnly={Boolean(item.isAddon)}
                            aria-label={item.isAddon ? `${item.name || 'Add-on'} HSN/SAC` : 'Line item HSN/SAC'}
                            className={item.isAddon ? 'quote-addon-readonly-input' : undefined}
                          />
                        </td>
                        <td>
                          {hasStructuredDetails ? (
                            <div
                              className="bundle-qty-display"
                              title="Automatically calculated as duration × onboardings"
                            >
                              {Number(item.qty) > 0 ? Number(item.qty).toLocaleString('en-IN') : '—'}
                            </div>
                          ) : (
                            <input
                              type="number"
                              min="1"
                              step="1"
                              inputMode="numeric"
                              value={item.qty}
                              onChange={(e) => handleLineChange(idx, 'qty', Number(e.target.value))}
                              aria-label={item.isAddon
                                ? `${item.name || 'Add-on'} quantity in ${item.billingUnit === 'device' ? 'devices' : 'employees'}`
                                : 'Line item quantity'}
                              title={item.isAddon
                                ? (item.billingUnit === 'device' ? 'Device quantity' : 'Employee quantity')
                                : undefined}
                            />
                          )}
                        </td>
                        <td>
                          {isBundleDetail ? (
                            <div className="bundle-rate-display" title="Edit the unit price in the bundle details">
                              ₹ {Number(item.rate || 0).toLocaleString('en-IN', { maximumFractionDigits: 2 })}
                            </div>
                          ) : item.isAddon ? (
                            <div
                              className="quote-addon-rate"
                              title={`${item.pricingType === ADDON_PRICING_TYPES.ONE_TIME ? 'One-time' : 'Recurring'} rate from the add-on catalogue`}
                            >
                              ₹ {Number(item.rate || 0).toLocaleString('en-IN', { maximumFractionDigits: 2 })}
                            </div>
                          ) : (
                            <input
                              type="number"
                              min="0"
                              value={item.rate}
                              onChange={(e) => handleLineChange(idx, 'rate', Number(e.target.value))}
                            />
                          )}
                        </td>
                        <td>
                          <select 
                            value={item.gstRate} 
                            onChange={(e) => handleLineChange(idx, 'gstRate', Number(e.target.value))}
                          >
                            <option value={0}>0%</option>
                            <option value={0.05}>5%</option>
                            <option value={0.12}>12%</option>
                            <option value={0.18}>18%</option>
                            <option value={0.28}>28%</option>
                          </select>
                        </td>
                        <td style={{ fontWeight: 700, textAlign: 'right', paddingRight: '8px', fontSize: '0.86rem', color: '#0f766e' }}>
                          ₹{lineTot.toLocaleString('en-IN', { maximumFractionDigits: 2 })}
                        </td>
                        <td className="quote-items-action-col">
                          <button 
                            type="button" 
                            onClick={() => handleRemoveLine(idx)}
                            className="quote-items-delete-btn"
                            title={item.isAddon ? `Remove ${item.name || 'add-on'}` : 'Remove row'}
                            aria-label={item.isAddon ? `Remove ${item.name || 'add-on'}` : 'Remove row'}
                          >
                            <Trash2 size={15} />
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <button 
              type="button" 
              onClick={() => handleAddLine()}
              className="btn btn-outline"
              style={{ fontSize: '0.8rem', padding: '6px 12px', color: '#0f766e', borderColor: '#99f6e4', backgroundColor: '#f0fdfa', display: 'inline-flex', alignItems: 'center', gap: '6px' }}
            >
              <Plus size={14} /> Add Line Item
            </button>
          </div>

          {/* Section 3: Totals & Summary */}
          <div className="quote-totals-container">
            <div>
              {docType !== 'proforma' && (
                <div className="quote-field" style={{ marginBottom: '14px' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
                    <label style={{ margin: 0, fontWeight: 600 }}>Terms & Conditions</label>
                    {docType === 'quotation' && (
                      <button
                        type="button"
                        onClick={() => setTerms(productCategory === 'biometric' ? DEFAULT_TERMS_BIOMETRIC_QUOTATION : DEFAULT_TERMS_QUOTATION)}
                        style={{
                          background: 'none',
                          border: 'none',
                          color: '#0f766e',
                          fontSize: '0.75rem',
                          cursor: 'pointer',
                          fontWeight: 600,
                          textDecoration: 'underline',
                          padding: 0
                        }}
                        title="Reset to official terms and conditions"
                      >
                        Reset to {productCategory === 'biometric' ? 'Official Biometric Terms' : 'Official WAHRMS Terms'}
                      </button>
                    )}
                  </div>
                  <textarea
                    rows={8}
                    value={terms}
                    onChange={(e) => setTerms(e.target.value)}
                    style={{ lineHeight: 1.45, fontSize: '0.84rem' }}
                  />
                </div>
              )}

              {(docType === 'proforma' || docType === 'po') && (
                <div style={{ background: '#fef2f2', border: '1px solid #fee2e2', borderRadius: '10px', padding: '12px', fontSize: '0.82rem', color: '#991b1b' }}>
                  <strong>Bank Account Snapshot:</strong><br />
                  Bank: {bankSnapshot.bankName} • A/C: {bankSnapshot.accountNumber} ({bankSnapshot.accountType}) • IFSC: {bankSnapshot.ifsc}
                </div>
              )}
            </div>

            <div className="quote-totals-card">
              <div className="quote-total-row">
                <span>Taxable Subtotal:</span>
                <strong>₹ {calc.taxableAmount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</strong>
              </div>

              {taxMode === 'intra' ? (
                <>
                  <div className="quote-total-row">
                    <span>CGST (Tamil Nadu):</span>
                    <span>₹ {calc.cgstTotal.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</span>
                  </div>
                  <div className="quote-total-row">
                    <span>SGST (Tamil Nadu):</span>
                    <span>₹ {calc.sgstTotal.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</span>
                  </div>
                </>
              ) : (
                <div className="quote-total-row">
                  <span>IGST (Inter-State):</span>
                  <span>₹ {calc.igstTotal.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</span>
                </div>
              )}

              <div className="quote-total-row">
                <span>Round Off:</span>
                <span>₹ {calc.roundOff.toFixed(2)}</span>
              </div>

              <div className="quote-total-row grand">
                <span>Grand Total:</span>
                <span>₹ {calc.grandTotal.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</span>
              </div>

              <div style={{ fontSize: '0.78rem', color: '#0f766e', fontWeight: 600, marginTop: '8px', fontStyle: 'italic', lineHeight: '1.4' }}>
                {numberToIndianWords(calc.grandTotal)}
              </div>
            </div>
          </div>
        </div>

        {/* Footer */}
        <div className="quote-modal-footer">
          <div style={{ fontSize: '0.82rem', color: '#64748b' }}>
            Tax Engine: <strong>{taxMode === 'intra' ? 'Intra-State (CGST 50% + SGST 50%)' : 'Inter-State (IGST 100%)'}</strong>
          </div>

          <div className="quote-footer-actions" style={{ display: 'flex', gap: '10px' }}>
            <button 
              type="button" 
              onClick={onClose} 
              className="btn btn-secondary"
              disabled={saving}
            >
              Cancel
            </button>
            <button 
              type="button" 
              onClick={handleOpenPdfPreview} 
              className="btn btn-outline"
              style={{
                color: docType === 'invoice' ? '#1e40af' : (docType === 'po' ? '#0369a1' : '#dc2626'),
                borderColor: docType === 'invoice' ? '#93c5fd' : (docType === 'po' ? '#bae6fd' : '#fca5a5'),
                backgroundColor: docType === 'invoice' ? '#eff6ff' : (docType === 'po' ? '#f0f9ff' : '#fef2f2'),
                display: 'flex',
                alignItems: 'center',
                gap: '6px'
              }}
              title="Preview document before downloading"
            >
              <Eye size={15} /> Preview & Download
            </button>
            {!isReadOnly && docType === 'quotation' && (!isEditMode || isExistingDraft) && (
              <button
                type="button"
                onClick={handleSaveDraft}
                className="btn btn-outline"
                style={{
                  color: '#0f766e',
                  borderColor: '#99f6e4',
                  backgroundColor: '#f0fdfa',
                  display: 'flex',
                  alignItems: 'center',
                  gap: '6px'
                }}
                disabled={saving}
                title="Save this quotation as a draft without issuing it"
              >
                <Save size={15} /> {saving && pendingSaveStatus === 'draft' ? 'Saving Draft...' : 'Save Draft'}
              </button>
            )}
            {!isReadOnly && (
              <button 
                type="button" 
                onClick={handleSaveAndIssue} 
                className="btn btn-primary"
                style={{ backgroundColor: docType === 'invoice' ? '#1d4ed8' : '#0f766e', borderColor: docType === 'invoice' ? '#1d4ed8' : '#0f766e', display: 'flex', alignItems: 'center', gap: '6px' }}
                disabled={saving}
              >
                <Check size={16} /> {saving
                  ? (pendingSaveStatus === 'draft' ? 'Saving...' : (isEditMode && !isExistingDraft ? 'Saving Changes...' : 'Issuing...'))
                  : (isEditMode && !isExistingDraft ? 'Save & Update' : `Issue ${docType === 'invoice' ? 'Tax Invoice' : (docType === 'po' ? 'PO' : docType.toUpperCase())}`)}
              </button>
            )}
          </div>
        </div>
      </div>

      {/* PDF Interactive Preview & Download Modal (lazy: pdfmake is heavy) */}
      {showPreviewModal && previewDocData && (
        <React.Suspense fallback={null}>
          <DocumentPdfPreviewModal
            isOpen={showPreviewModal}
            onClose={() => setShowPreviewModal(false)}
            docData={previewDocData}
            title={`${docType === 'invoice' ? 'Tax Invoice' : (docType === 'po' ? 'Purchase Order' : (docType === 'proforma' ? 'Proforma Invoice' : 'Quotation'))} Preview`}
          />
        </React.Suspense>
      )}
    </div>
  );
}
