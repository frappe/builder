import type Block from "@/block";
import { toRaw } from "vue";
import type { FieldLocation, FieldMatch, SearchDocument, SearchResults } from "./document";
import { clone, getIn, type BlockFields, type FieldPath, type SearchField } from "./fields";
import type { ReplacementInput } from "./query";
import { rewriteTextNodes } from "./textNodes";

// old/new are the whole value at path on the block's own data; undefined means absent (new: delete the key)
export interface FieldOp {
	blockId: string;
	path: FieldPath;
	old: unknown;
	new: unknown;
}

export interface ApplyResult {
	applied: FieldOp[];
	conflicts: FieldOp[];
}

interface PlannedOp {
	op: FieldOp;
	// occurrences the op replaces
	replaced: number;
	// occurrence keys the op moves: where a match it leaves alone sits once it lands; null when gone
	moves: Map<string, string | null>;
}

/** The ops a replace makes, and what each one replaces and moves. */
export class ReplacePlan {
	constructor(private planned: PlannedOp[] = []) {}

	get ops() {
		return this.planned.map(({ op }) => op);
	}

	get replaced() {
		return this.count(this.ops);
	}

	// the occurrences these ops replace, e.g. only the ones that applied
	count(ops: FieldOp[]) {
		return this.only(ops).reduce((total, { replaced }) => total + replaced, 0);
	}

	// old key → new key for the matches these ops leave alone, so exclusions can follow them
	moves(ops: FieldOp[]) {
		return new Map(this.only(ops).flatMap(({ moves }) => [...moves]));
	}

	private only(ops: FieldOp[]) {
		const wanted = new Set(ops);
		return this.planned.filter(({ op }) => wanted.has(op));
	}
}

type KeyType = "string" | "number";
const VALUE: KeyType[] = [];
const MAP_KEY: KeyType[] = ["string"];
// what an op's path may name below each block field: a string is a map key, a number a list index
const PATH_SHAPES = new Map<unknown, KeyType[][]>([
	["innerHTML", [VALUE]],
	["blockName", [VALUE]],
	["element", [VALUE]],
	["classes", [VALUE]],
	["baseStyles", [MAP_KEY]],
	["tabletStyles", [MAP_KEY]],
	["mobileStyles", [MAP_KEY]],
	["attributes", [MAP_KEY]],
	["customAttributes", [MAP_KEY]],
	["dataKey", [MAP_KEY]],
	["dynamicValues", [VALUE, ["number", "string"]]],
]);
const UNSAFE_KEYS = new Set(["__proto__", "prototype", "constructor"]);

const isKey = (key: unknown, type: KeyType) =>
	type === "number"
		? Number.isInteger(key) && (key as number) >= 0
		: typeof key === type && !UNSAFE_KEYS.has(key as string);

// the canvas throws while rendering a block whose tag isn't a valid element name
const isTagName = (value: string) => /^[a-z][a-z0-9-]*$/i.test(value);

// keeps fontWeight: 600 a number when the replaced value is still numeric
const restoreType = (field: SearchField, value: string) =>
	field.numeric && value.trim() !== "" && !isNaN(Number(value)) ? Number(value) : value;

export function isWritablePath(path: unknown): path is FieldPath {
	const shapes = Array.isArray(path) ? PATH_SHAPES.get(path[0]) : undefined;
	if (!shapes) return false;
	const keys = (path as unknown[]).slice(1);
	return shapes.some(
		(shape) => shape.length === keys.length && keys.every((key, index) => isKey(key, shape[index])),
	);
}

// absent, null and undefined are the same value, as they are on the server
export function isEqual(a: unknown, b: unknown): boolean {
	if (a == null || b == null) return a == b;
	if (typeof a !== "object" || typeof b !== "object") return a === b;
	if (Array.isArray(a) !== Array.isArray(b)) return false;
	const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
	return [...keys].every((key) => isEqual((a as any)[key], (b as any)[key]));
}

// a result that must not be written, e.g. a tag that isn't a valid element name
const DROP = Symbol("drop");

// where a field's value sits once an edit lands, and how far its text shifted beyond the replacements
type MovedField = Omit<FieldLocation, "blockId"> & { shift: number };

// the edits made to one path of one block, folded into its new whole value
abstract class PathEdit {
	replaced = 0;

	constructor(
		protected block: BlockFields,
		protected path: FieldPath,
	) {}

	add(field: SearchField, value: string, count: number) {
		this.set(field, value);
		this.replaced += count;
	}

	toOp(): FieldOp | null {
		const old = clone(this.block.ownValue(this.path));
		const value = this.result();
		if (value === DROP || isEqual(old, value)) return null;
		return { blockId: this.block.blockId, path: this.path, old, new: value };
	}

	// where one of this path's fields sits once the op lands; null when it's gone
	moved(field: SearchField): MovedField | null {
		return { path: field.path, index: field.index, shift: 0 };
	}

	protected abstract set(field: SearchField, value: string): void;
	protected abstract result(): unknown;
}

class ValueEdit extends PathEdit {
	private field?: SearchField;
	private value = "";

	protected set(field: SearchField, value: string) {
		this.field = field;
		this.value = value;
	}

	protected result() {
		const field = this.field!;
		const trimmed = this.value.trim();
		if (field.kind === "tag") return isTagName(trimmed) ? trimmed.toLowerCase() : DROP;
		if (field.kind === "style") return trimmed ? restoreType(field, trimmed) : undefined;
		if (field.kind === "attribute") return restoreType(field, this.value);
		return this.value;
	}

	moved(field: SearchField) {
		const trims = field.kind === "tag" || field.kind === "style";
		const text = trims ? this.value.trim() : this.value;
		const result = this.result();
		// a number may print differently from the text it was read from
		const kept =
			result !== DROP && result !== undefined && String(result).toLowerCase() === text.toLowerCase();
		if (!kept) return null;
		const trimmedStart = trims ? this.value.length - this.value.trimStart().length : 0;
		return { ...super.moved(field)!, shift: -trimmedStart };
	}
}

class TextEdit extends PathEdit {
	private texts = new Map<number, string>();

	protected set(field: SearchField, value: string) {
		this.texts.set(field.index!, value);
	}

	protected result() {
		return rewriteTextNodes(this.block.innerHTML().value, this.texts);
	}

	// a text node emptied by the replace is gone once the HTML is parsed again
	moved(field: SearchField) {
		const emptied = [...this.texts].filter(([index, text]) => index < field.index! && !text).length;
		return { path: field.path, index: field.index! - emptied, shift: 0 };
	}
}

class ClassEdit extends PathEdit {
	private classes = this.block.classes();
	private values = [...this.classes.own];

	protected set(field: SearchField, value: string) {
		this.values[field.index! - this.classes.inherited.length] = value.trim();
	}

	protected result() {
		return this.values.filter(Boolean);
	}

	// emptied classes are dropped from the list, moving the ones after them up
	moved(field: SearchField) {
		const inherited = this.classes.inherited.length;
		if (field.index! < inherited) return super.moved(field);
		const before = this.values.slice(0, field.index! - inherited).filter(Boolean).length;
		return { path: field.path, index: inherited + before, shift: 0 };
	}
}

// overriding an inherited dynamic value appends it to the instance's own list
class DynamicValuesEdit extends PathEdit {
	private dynamicValues = this.block.dynamicValues();
	private values = clone(this.dynamicValues.own);
	// position in the inherited values → position in the instance's own list once overridden
	private overridden = new Map<number, number>();

	protected set(field: SearchField, key: string) {
		const index = field.index!;
		const own = this.dynamicValues.own.length;
		if (index < own) this.values[index] = { ...this.values[index], key };
		else {
			this.overridden.set(index - own, this.values.length);
			this.values.push({ ...clone(this.dynamicValues.inherited[index - own]), key });
		}
	}

	protected result() {
		return this.values;
	}

	moved(field: SearchField) {
		const index = this.movedIndex(field.index!);
		if (index < 0) return null;
		// once no inherited value has a key, each value is edited on its own path again
		return this.stillInherited().some(({ value }) => value.key)
			? { path: ["dynamicValues"], index, shift: 0 }
			: { path: ["dynamicValues", index, "key"], index: undefined, shift: 0 };
	}

	// the effective list is the own values, then the inherited ones they don't override
	private movedIndex(index: number) {
		const position = index - this.dynamicValues.own.length;
		if (position < 0) return index;
		const overridden = this.overridden.get(position);
		if (overridden !== undefined) return overridden;
		const kept = this.stillInherited().findIndex((entry) => entry.position === position);
		return kept < 0 ? -1 : this.values.length + kept;
	}

	private stillInherited() {
		const properties = new Set(this.values.map((value) => value?.property));
		return this.dynamicValues.inherited
			.map((value, position) => ({ value, position }))
			.filter(({ value }) => !properties.has(value.property));
	}
}

function createEdit(block: BlockFields, { kind, path }: SearchField): PathEdit {
	if (kind === "text") return new TextEdit(block, path);
	if (kind === "class") return new ClassEdit(block, path);
	if (kind === "data" && path.length === 1) return new DynamicValuesEdit(block, path);
	return new ValueEdit(block, path);
}

// one replaced occurrence, and how much longer it made the field
interface Replaced {
	start: number;
	delta: number;
}

// applies the included occurrences right to left, so the offsets of the ones before stay valid
function replaceInField(
	results: SearchResults,
	match: FieldMatch,
	replacement: ReplacementInput,
	excludedKeys: ReadonlySet<string>,
) {
	let value = match.field.value;
	const replaced: Replaced[] = [];
	for (const occurrence of [...match.occurrences].reverse()) {
		if (excludedKeys.has(occurrence.key)) continue;
		const text = results.replacementText(match, occurrence, replacement);
		if (text === null) continue;
		value = value.slice(0, occurrence.start) + text + value.slice(occurrence.end);
		replaced.push({ start: occurrence.start, delta: text.length - (occurrence.end - occurrence.start) });
	}
	return { value, replaced };
}

// where each match the op leaves alone in this field ends up, keyed by its old key
function recordMoves(
	document: SearchDocument,
	match: FieldMatch,
	replaced: Replaced[],
	edit: PathEdit,
	moves: Map<string, string | null>,
) {
	const moved = edit.moved(match.field);
	const done = new Set(replaced.map(({ start }) => start));
	for (const { start, key } of match.occurrences) {
		if (done.has(start)) continue;
		const shift = replaced.reduce(
			(total, r) => (r.start < start ? total + r.delta : total),
			moved?.shift ?? 0,
		);
		const location = moved && { blockId: match.field.blockId, path: moved.path, index: moved.index };
		const newKey = location ? document.occurrenceKey(location, start + shift) : null;
		if (newKey !== key) moves.set(key, newKey);
	}
}

const editKey = ({ blockId, path }: SearchField) => `${blockId}|${path.join(".")}`;

export function buildOps(
	results: SearchResults,
	replacement: ReplacementInput,
	excludedKeys: ReadonlySet<string> = new Set(),
): ReplacePlan {
	const edits = new Map<string, PathEdit>();
	const replacedIn = new Map<FieldMatch, Replaced[]>();
	for (const match of results.matches) {
		const { value, replaced } = replaceInField(results, match, replacement, excludedKeys);
		const block = results.document.block(match.field.blockId);
		if (!replaced.length || !block) continue;
		replacedIn.set(match, replaced);
		const key = editKey(match.field);
		if (!edits.has(key)) edits.set(key, createEdit(block, match.field));
		edits.get(key)!.add(match.field, value, replaced.length);
	}
	const planned = new Map<PathEdit, PlannedOp>();
	for (const edit of edits.values()) {
		const op = edit.toOp();
		if (op) planned.set(edit, { op, replaced: edit.replaced, moves: new Map() });
	}
	// a field the op rewrites without replacing in it can still move, e.g. a text node after an emptied one
	for (const match of results.matches) {
		const edit = edits.get(editKey(match.field));
		const plannedOp = edit && planned.get(edit);
		if (plannedOp) recordMoves(results.document, match, replacedIn.get(match) ?? [], edit, plannedOp.moves);
	}
	return new ReplacePlan([...planned.values()]);
}

interface OpTarget {
	read(path: FieldPath): unknown;
	write(path: FieldPath, value: unknown): boolean;
}

// creates missing containers on the way; false when something in the way isn't an object
function setIn(target: any, path: FieldPath, value: unknown) {
	let parent = target;
	for (let i = 0; i < path.length - 1; i++) {
		if (parent[path[i]] == null) parent[path[i]] = typeof path[i + 1] === "number" ? [] : {};
		parent = parent[path[i]];
		if (typeof parent !== "object") return false;
	}
	const key = path[path.length - 1];
	if (value === undefined) delete parent[key];
	else parent[key] = clone(value);
	return true;
}

class JsonTarget implements OpTarget {
	constructor(private block: BlockOptions) {}

	read(path: FieldPath) {
		return getIn(this.block, path);
	}

	write(path: FieldPath, value: unknown) {
		return setIn(this.block, path, value);
	}
}

// writes go through the reactive block so the canvas re-renders
class LiveTarget implements OpTarget {
	constructor(private block: Block) {}

	read(path: FieldPath) {
		return toRaw(getIn(this.block, path));
	}

	write(path: FieldPath, value: unknown) {
		if (path.length === 1 && path[0] === "innerHTML") {
			this.block.setInnerHTML((value ?? "") as string);
			return true;
		}
		return setIn(this.block, path, value);
	}
}

function applyOps(ops: FieldOp[], findTarget: (blockId: string) => OpTarget | null): ApplyResult {
	const result: ApplyResult = { applied: [], conflicts: [] };
	for (const op of ops) {
		const target = isWritablePath(op.path) ? findTarget(op.blockId) : null;
		const applied = Boolean(target && isEqual(target.read(op.path), op.old) && target.write(op.path, op.new));
		(applied ? result.applied : result.conflicts).push(op);
	}
	return result;
}

function indexTree(root: BlockOptions, blocks = new Map<string, BlockOptions>()) {
	if (root.blockId) blocks.set(root.blockId, root);
	(root.children || []).filter(Boolean).forEach((child) => indexTree(child as BlockOptions, blocks));
	return blocks;
}

export function applyOpsToTree(root: BlockOptions, ops: FieldOp[]) {
	const blocks = indexTree(root);
	return applyOps(ops, (blockId) => {
		const block = blocks.get(blockId);
		return block ? new JsonTarget(block) : null;
	});
}

// the caller batches this in one history step (history.pause() … resume(pauseId, true, true))
export function applyOpsToBlocks(findBlock: (blockId: string) => Block | null | undefined, ops: FieldOp[]) {
	return applyOps(ops, (blockId) => {
		const block = findBlock(blockId);
		return block ? new LiveTarget(block) : null;
	});
}

// the op that puts a replaced value back, landing only while the field still holds what the replace wrote
export const invertOp = (op: FieldOp): FieldOp => ({ ...op, old: op.new, new: op.old });
