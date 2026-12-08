import type { SearchDocument, SearchResults } from "./document";
import type { FieldPath, SearchField } from "./fields";
import { isEqual, type FieldOp } from "./ops";

interface Baseline {
	// the index the keys were made against
	document: SearchDocument;
	// our own replace's ops on it since, which the keys already follow
	ops: FieldOp[];
	// units that held exclusions when something else changed them: whenever one changes again, even
	// by coming back after a delete, all of its matches are excluded
	tainted: ReadonlySet<string>;
}

// what one edit rewrites as a whole: a style or attribute, or all of a block's text, classes or dynamic
// values, whose occurrence keys shift together
function unitOf(blockId: string, path: FieldPath) {
	const end = path.findIndex((key) => typeof key === "number");
	return `${blockId}|${(end === -1 ? path : path.slice(0, end)).join(".")}`;
}

// each document's fields by unit, read once per index
const unitFields = new WeakMap<SearchDocument, Map<string, SearchField[]>>();

function fieldsOf(document: SearchDocument, unit: string) {
	if (!unitFields.has(document)) {
		const units = new Map<string, SearchField[]>();
		for (const field of document.fields()) {
			const key = unitOf(field.blockId, field.path);
			if (!units.has(key)) units.set(key, []);
			units.get(key)!.push(field);
		}
		unitFields.set(document, units);
	}
	return unitFields.get(document)!.get(unit) ?? [];
}

// where a field sits is part of its keys, and blank text nodes, empty classes and keyless dynamic
// values count towards it without being fields: adding or removing one moves the keys while every
// value stays the same
const sameField = (a: SearchField, b: SearchField) =>
	a.value === b.value && a.index === b.index && a.path.join(".") === b.path.join(".");

const sameFields = (a: SearchField[], b: SearchField[]) =>
	a.length === b.length && a.every((field, i) => sameField(field, b[i]));

// the unit holds what our own ops wrote, and nothing else changed it
function isOwnChange({ ops }: Baseline, after: SearchDocument, unit: string) {
	const unitOps = ops.filter((op) => unitOf(op.blockId, op.path) === unit);
	return (
		unitOps.length > 0 && unitOps.every((op) => isEqual(after.block(op.blockId)?.ownValue(op.path), op.new))
	);
}

// the document's keys grouped by the unit of the field they were made in; orphans are keys whose
// field neither index has, which refer to nothing
function keysByUnit(keys: ReadonlySet<string>, before: SearchDocument, after: SearchDocument) {
	const units = new Map<string, string[]>();
	const orphans: string[] = [];
	for (const key of keys) {
		if (!key.startsWith(`${after.id}|`)) continue;
		const field = before.fieldOf(key) ?? after.fieldOf(key);
		if (!field) {
			orphans.push(key);
			continue;
		}
		const unit = unitOf(field.blockId, field.path);
		if (!units.has(unit)) units.set(unit, []);
		units.get(unit)!.push(key);
	}
	return { units, orphans };
}

// excludes every match the results have in the unit
function excludeAll(keys: Set<string>, results: SearchResults, unit: string) {
	for (const { field, occurrences } of results.matches) {
		if (unitOf(field.blockId, field.path) === unit) occurrences.forEach(({ key }) => keys.add(key));
	}
}

// carries the document's keys over to the index in `results`, and returns its tainted units: a unit
// holding some, or tainted already, that anything but our own replace changed has all of its matches excluded
function carryKeys(keys: Set<string>, baseline: Baseline, results: SearchResults) {
	const before = baseline.document;
	const after = results.document;
	const { units, orphans } = keysByUnit(keys, before, after);
	orphans.forEach((key) => keys.delete(key));
	const tainted = new Set(baseline.tainted);
	for (const unit of new Set([...units.keys(), ...baseline.tainted])) {
		if (sameFields(fieldsOf(before, unit), fieldsOf(after, unit))) continue;
		if (isOwnChange(baseline, after, unit)) continue;
		units.get(unit)?.forEach((key) => keys.delete(key));
		excludeAll(keys, results, unit);
		tainted.add(unit);
	}
	return tainted;
}

/**
 * Excluded matches, keyed by where they start, and the indexes they were made against. Our own
 * replace moves the keys with their matches; any other change to a field holding some (typing on the
 * canvas, another editor's ops, undo) excludes all of that field's matches, as keys at old offsets
 * could miss their match or land on another. The field stays tainted, so its matches are excluded
 * again when it comes back after a delete, until its exclusions are cleared by hand.
 */
export class Exclusions {
	private holdsTainted?: boolean;

	constructor(
		readonly keys: ReadonlySet<string> = new Set(),
		// per document id
		private baselines: ReadonlyMap<string, Baseline> = new Map(),
	) {}

	get size() {
		return this.keys.size;
	}

	// some field edited elsewhere still holds exclusions, as all of its matches were excluded
	get edited() {
		this.holdsTainted ??= this.taintedUnits(this.keys).size > 0;
		return this.holdsTainted;
	}

	has(key: string) {
		return this.keys.has(key);
	}

	// excludes the keys, or includes them when all are excluded; they were made in these documents
	toggle(keys: string[], documents: SearchDocument[]) {
		const next = new Set(this.keys);
		const include = keys.every((key) => next.has(key));
		keys.forEach((key) => (include ? next.delete(key) : next.add(key)));
		const baselines = new Map(this.baselines);
		for (const document of documents) {
			if (!baselines.has(document.id)) baselines.set(document.id, { document, ops: [], tainted: new Set() });
		}
		const toggled = new Exclusions(next, baselines);
		return include ? toggled.untaint(keys) : toggled;
	}

	// after our own replace: keys follow their matches (a key moved to null is gone), and what the
	// applied ops wrote, per document id, isn't an edit
	replaced(moves: Map<string, string | null>, applied: Map<string, FieldOp[]>) {
		const moved = [...this.keys].map((key) => (moves.has(key) ? moves.get(key) : key));
		const baselines = new Map(this.baselines);
		for (const [id, ops] of applied) {
			const baseline = baselines.get(id);
			if (baseline) baselines.set(id, { ...baseline, ops: [...baseline.ops, ...ops] });
		}
		const keys = new Set(moved.filter((key): key is string => Boolean(key)));
		return new Exclusions(keys, baselines);
	}

	// the exclusions on the documents as indexed now; unchanged when none was indexed again
	carry(current: SearchResults[]): Exclusions {
		const reindexed = current.filter(
			({ document }) => this.baselines.get(document.id)?.document !== document,
		);
		if (!reindexed.length) return this;
		const keys = new Set(this.keys);
		const baselines = new Map(this.baselines);
		for (const results of reindexed) {
			const { document } = results;
			const baseline = this.baselines.get(document.id);
			const tainted = baseline ? carryKeys(keys, baseline, results) : new Set<string>();
			baselines.set(document.id, { document, ops: [], tainted });
		}
		return new Exclusions(keys, baselines);
	}

	// a tainted unit whose last exclusions the user included is theirs again
	private untaint(included: string[]) {
		const held = this.taintedUnits(this.keys);
		const baselines = new Map(this.baselines);
		for (const [id, units] of this.taintedUnits(included)) {
			const baseline = baselines.get(id)!;
			const tainted = new Set(baseline.tainted);
			for (const unit of units) if (!held.get(id)?.has(unit)) tainted.delete(unit);
			baselines.set(id, { ...baseline, tainted });
		}
		return new Exclusions(this.keys, baselines);
	}

	// the tainted units the keys are in, per document id
	private taintedUnits(keys: Iterable<string>) {
		const units = new Map<string, Set<string>>();
		for (const key of keys) {
			const found = this.taintedUnitOf(key);
			if (!found) continue;
			const [id, unit] = found;
			if (!units.has(id)) units.set(id, new Set());
			units.get(id)!.add(unit);
		}
		return units;
	}

	// read from the index the key was made against
	private taintedUnitOf(key: string): [string, string] | null {
		for (const [id, { document, tainted }] of this.baselines) {
			if (!tainted.size || !key.startsWith(`${id}|`)) continue;
			const field = document.fieldOf(key);
			const unit = field && unitOf(field.blockId, field.path);
			if (unit && tainted.has(unit)) return [id, unit];
		}
		return null;
	}
}
