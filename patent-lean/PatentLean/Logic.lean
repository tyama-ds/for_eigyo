/-
  検索式の論理。
  検索式を命題論理の式として表し、「どの特許に対しても成り立つ関係」を機械的に判定する。
  判定の正しさは下の定理で Lean が検査している（`lake build` が通る＝証明が通っている）。

  ・`decide_valid_sound`   … 「常に真」と判定した式は、どんな特許に対しても真
  ・`decide_counter_sound` … 「反例あり」と返した割り当てでは、式は実際に偽
  ・`implies_sound`        … 「A ならば B」と判定したら、A に当たる特許は必ず B にも当たる
  ・`equiv_sound`          … 「同値」と判定したら、どんな特許でも当たり外れが一致する
-/
namespace PatentLean.Logic

/-- 検索条件の最小単位。`kind` は TEXT / IPC / FI / F-TERM / CPC。 -/
structure Atom where
  kind : String
  value : String
  deriving DecidableEq, Repr, Inhabited

def Atom.show (a : Atom) : String := s!"{a.kind}=\"{a.value}\""

/-- 検索式。 -/
inductive Expr where
  | const (b : Bool)
  | atom (a : Atom)
  | and (l r : Expr)
  | or (l r : Expr)
  | not (e : Expr)
  deriving DecidableEq, Repr, Inhabited

namespace Expr

/-- 割り当て `σ`（各条件がその特許に当たるかどうか）のもとでの式の値。 -/
def eval (σ : Atom → Bool) : Expr → Bool
  | const b => b
  | atom a => σ a
  | and l r => eval σ l && eval σ r
  | or l r => eval σ l || eval σ r
  | not e => !eval σ e

/-- 式に現れる条件（重複あり・出現順）。 -/
def atoms : Expr → List Atom
  | const _ => []
  | atom a => [a]
  | and l r => atoms l ++ atoms r
  | or l r => atoms l ++ atoms r
  | not e => atoms e

def size : Expr → Nat
  | const _ => 1
  | atom _ => 1
  | and l r => size l + size r + 1
  | or l r => size l + size r + 1
  | not e => size e + 1

/-- 式の値は、式に現れる条件の値だけで決まる。 -/
theorem eval_congr {σ τ : Atom → Bool} :
    ∀ e : Expr, (∀ a, a ∈ atoms e → σ a = τ a) → eval σ e = eval τ e := by
  intro e
  induction e with
  | const b => intro _; rfl
  | atom a => intro h; exact h a (by simp [atoms])
  | and l r ihl ihr =>
    intro h
    have hl := ihl (fun a ha => h a (by simp [atoms, ha]))
    have hr := ihr (fun a ha => h a (by simp [atoms, ha]))
    simp [eval, hl, hr]
  | or l r ihl ihr =>
    intro h
    have hl := ihl (fun a ha => h a (by simp [atoms, ha]))
    have hr := ihr (fun a ha => h a (by simp [atoms, ha]))
    simp [eval, hl, hr]
  | not e ih =>
    intro h
    have he := ih (fun a ha => h a (by simp [atoms, ha]))
    simp [eval, he]

/-! ### 定数をたたみ込みながら式を組み立てる -/

def mkAnd : Expr → Expr → Expr
  | const true, r => r
  | const false, _ => const false
  | l, const true => l
  | _, const false => const false
  | l, r => and l r

def mkOr : Expr → Expr → Expr
  | const true, _ => const true
  | const false, r => r
  | _, const true => const true
  | l, const false => l
  | l, r => or l r

def mkNot : Expr → Expr
  | const b => const (!b)
  | not e => e
  | e => not e

theorem eval_mkAnd (σ : Atom → Bool) (l r : Expr) :
    eval σ (mkAnd l r) = (eval σ l && eval σ r) := by
  unfold mkAnd
  split <;> simp [eval]

theorem eval_mkOr (σ : Atom → Bool) (l r : Expr) :
    eval σ (mkOr l r) = (eval σ l || eval σ r) := by
  unfold mkOr
  split <;> simp [eval]

theorem eval_mkNot (σ : Atom → Bool) (e : Expr) :
    eval σ (mkNot e) = !eval σ e := by
  unfold mkNot
  split <;> simp [eval]

/-- 条件 `a` の値を `b` に固定し、定数をたたみ込む。 -/
def subst (a : Atom) (b : Bool) : Expr → Expr
  | const c => const c
  | atom x => if x = a then const b else atom x
  | and l r => mkAnd (subst a b l) (subst a b r)
  | or l r => mkOr (subst a b l) (subst a b r)
  | not e => mkNot (subst a b e)

/-- 割り当ての 1 か所だけを書き換える。 -/
def update (σ : Atom → Bool) (a : Atom) (b : Bool) : Atom → Bool :=
  fun x => if x = a then b else σ x

theorem eval_subst (σ : Atom → Bool) (a : Atom) (b : Bool) :
    ∀ e : Expr, eval σ (subst a b e) = eval (update σ a b) e := by
  intro e
  induction e with
  | const c => rfl
  | atom x =>
    by_cases h : x = a <;> simp [subst, eval, update, h]
  | and l r ihl ihr => simp [subst, eval, eval_mkAnd, ihl, ihr]
  | or l r ihl ihr => simp [subst, eval, eval_mkOr, ihl, ihr]
  | not e ih => simp [subst, eval, eval_mkNot, ih]

theorem update_self (σ : Atom → Bool) (a : Atom) : update σ a (σ a) = σ := by
  funext x
  by_cases h : x = a <;> simp [update, h]

/-! ### 恒真性の判定 -/

/-- 判定の結果。 -/
inductive Verdict where
  /-- どの割り当てでも真。 -/
  | valid
  /-- この割り当てで偽になる（ここに無い条件は「当たらない」とする）。 -/
  | counter (assign : List (Atom × Bool))
  /-- 打ち切り（通常は起きない）。 -/
  | unknown
  deriving Repr

/-- 反例の割り当てを関数に直す。 -/
def assignOf : List (Atom × Bool) → Atom → Bool
  | [] => fun _ => false
  | (a, b) :: rest => update (assignOf rest) a b

/-- 条件を 1 つずつ真・偽に場合分けして、式が常に真かを調べる。
    場合分けのたびに定数をたたみ込むので、決着のついた枝はそれ以上たどらない。 -/
def decide : Nat → Expr → Verdict
  | 0, e =>
    match atoms e with
    | [] => if eval (fun _ => false) e then .valid else .counter []
    | _ :: _ => .unknown
  | fuel + 1, e =>
    match atoms e with
    | [] => if eval (fun _ => false) e then .valid else .counter []
    | a :: _ =>
      match decide fuel (subst a true e) with
      | .counter p => .counter ((a, true) :: p)
      | .unknown => .unknown
      | .valid =>
        match decide fuel (subst a false e) with
        | .counter p => .counter ((a, false) :: p)
        | .unknown => .unknown
        | .valid => .valid

private theorem eval_closed {e : Expr} (h : atoms e = []) (σ τ : Atom → Bool) :
    eval σ e = eval τ e :=
  eval_congr e (fun a ha => by simp [h] at ha)

/-- 「常に真」と判定した式は、どんな割り当てでも真。 -/
theorem decide_valid_sound :
    ∀ (fuel : Nat) (e : Expr), decide fuel e = .valid → ∀ σ, eval σ e = true := by
  intro fuel
  induction fuel with
  | zero =>
    intro e h σ
    unfold decide at h
    split at h
    · rename_i hat
      split at h
      · rename_i hv; rw [eval_closed hat σ (fun _ => false)]; exact hv
      · cases h
    · cases h
  | succ n ih =>
    intro e h σ
    unfold decide at h
    split at h
    · rename_i hat
      split at h
      · rename_i hv; rw [eval_closed hat σ (fun _ => false)]; exact hv
      · cases h
    · rename_i a _ hat
      split at h
      · cases h
      · cases h
      · rename_i ht
        split at h
        · cases h
        · cases h
        · rename_i hf
          have key : eval σ (subst a (σ a) e) = true := by
            cases hσ : σ a with
            | true => exact ih _ ht σ
            | false => exact ih _ hf σ
          rw [eval_subst, update_self] at key
          exact key

/-- 「反例あり」と返した割り当てでは、式は実際に偽。 -/
theorem decide_counter_sound :
    ∀ (fuel : Nat) (e : Expr) (p : List (Atom × Bool)),
      decide fuel e = .counter p → eval (assignOf p) e = false := by
  intro fuel
  induction fuel with
  | zero =>
    intro e p h
    unfold decide at h
    split at h
    · rename_i hat
      split at h
      · cases h
      · rename_i hv
        cases h
        simpa [assignOf] using hv
    · cases h
  | succ n ih =>
    intro e p h
    unfold decide at h
    split at h
    · rename_i hat
      split at h
      · cases h
      · rename_i hv
        cases h
        simpa [assignOf] using hv
    · rename_i a _ hat
      split at h
      · rename_i q hq
        cases h
        have := ih _ q hq
        rw [eval_subst] at this
        simpa [assignOf] using this
      · cases h
      · split at h
        · rename_i q hq
          cases h
          have := ih _ q hq
          rw [eval_subst] at this
          simpa [assignOf] using this
        · cases h
        · cases h

/-- 場合分けの回数の上限。条件の数だけあれば必ず決着する。 -/
def fuelFor (e : Expr) : Nat := (atoms e).length + 1

/-- 式が常に真かを判定する。 -/
def tautology (e : Expr) : Verdict := decide (fuelFor e) e

/-- 「前提 `hyp` のもとで `a` ならば `b`」を式にしたもの。 -/
def impliesExpr (hyp a b : Expr) : Expr := or (not (and hyp a)) b

/-- 前提 `hyp` のもとで、`a` に当たるものは必ず `b` にも当たるか。 -/
def checkImplies (hyp a b : Expr) : Verdict := tautology (impliesExpr hyp a b)

/-- 「A ならば B」と判定したら、前提を満たすどの割り当てでも、A が真なら B も真。 -/
theorem implies_sound (hyp a b : Expr) (h : checkImplies hyp a b = .valid) :
    ∀ σ, eval σ hyp = true → eval σ a = true → eval σ b = true := by
  intro σ hh ha
  have := decide_valid_sound _ _ h σ
  simpa [impliesExpr, eval, hh, ha] using this

/-- 「同値」と判定したら、前提を満たすどの割り当てでも、2 つの式の値は一致する。 -/
theorem equiv_sound (hyp a b : Expr)
    (h₁ : checkImplies hyp a b = .valid) (h₂ : checkImplies hyp b a = .valid) :
    ∀ σ, eval σ hyp = true → eval σ a = eval σ b := by
  intro σ hh
  have f := implies_sound hyp a b h₁ σ hh
  have g := implies_sound hyp b a h₂ σ hh
  cases ha : eval σ a <;> cases hb : eval σ b <;> simp_all

/-- 検索の言葉での言い換え：`a ⇒ b` が示せたなら、どんな特許の集まりでも、
    `a` のヒットは `b` のヒットに含まれる。`sat p` は特許 `p` が各条件に当たるかどうか。 -/
theorem hits_subset {α : Type} (sat : α → Atom → Bool) (hyp a b : Expr)
    (h : checkImplies hyp a b = .valid) (ps : List α)
    (hhyp : ∀ p, p ∈ ps → eval (sat p) hyp = true) :
    ∀ p, p ∈ ps.filter (fun p => eval (sat p) a) → p ∈ ps.filter (fun p => eval (sat p) b) := by
  intro p hp
  rw [List.mem_filter] at hp ⊢
  exact ⟨hp.1, implies_sound hyp a b h (sat p) (hhyp p hp.1) hp.2⟩

end Expr
end PatentLean.Logic
