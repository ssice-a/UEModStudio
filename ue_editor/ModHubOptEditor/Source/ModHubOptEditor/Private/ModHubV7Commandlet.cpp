#include "ModHubV7Commandlet.h"
#include "ModHubGraphBuilder.h"

DEFINE_LOG_CATEGORY(LogModHubV6);

UModHubV7Commandlet::UModHubV7Commandlet()
{
    IsClient = false;
    IsEditor = true;
    IsServer = false;
    LogToConsole = true;
}

namespace ModHubV7
{
    using ModHubV6::FBPContext;

    // ProcessSingleActorForMods(TargetActor) -- the only per-actor hot path used by every class scan
    // (PresentalRole / PlotActorBase / SequenceCharacterActor / InteractingPlotActor / pawn / view target).
    //
    // V5.1 cost per actor: IsShowcaseActor (24 nodes) + per component GetObjectName (FString alloc) + string map lookup.
    // V7 cost per actor:   GetComponentsByClass + per component GetSkinnedAsset + O(1) pointer map lookup.
    // String resolution / IsShowcaseActor only run for never-seen assets or real mod meshes.
    static void Build_ProcessSingleActorForMods(FBPContext& C, UBlueprint* HubBP)
    {
        UEdGraph* G = C.FindGraph(HubBP, TEXT("ProcessSingleActorForMods"));
        UK2Node_FunctionEntry* Entry = nullptr;
        UK2Node_FunctionResult* Res = nullptr;
        if (!C.ClearFunctionBody(G, Entry, Res)) return;

        C.AddLocalVar(HubBP, G, TEXT("L_Comps"), FBPContext::ObjectType(UActorComponent::StaticClass(), true));
        C.AddLocalVar(HubBP, G, TEXT("L_Asset"), FBPContext::ObjectType(USkinnedAsset::StaticClass()));
        C.AddLocalVar(HubBP, G, TEXT("L_ModIdx"), FBPContext::IntType(), TEXT("-1"));
        C.AddLocalVar(HubBP, G, TEXT("L_Now"), FBPContext::DoubleType(), TEXT("0.0"));

        UEdGraphPin* ActorPin = C.Pin(Entry, TEXT("TargetActor"), EGPD_Output);
        if (!ActorPin) return;

        // --- 0. valid actor ---
        auto* ValidA = C.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(200, 160));
        C.ConnectPins(ActorPin, C.Pin(ValidA, TEXT("Object"), EGPD_Input));
        auto* BrA = C.MakeBranch(G, FVector2D(380, 0));
        C.ConnectThen(Entry, BrA);
        C.Connect(ValidA, TEXT("ReturnValue"), BrA, TEXT("Condition"));

        // --- 1. negative-cache maintenance: clear when BoundConfigs count changed, cache > 160 entries, or every 30 s ---
        auto* TimeCall = C.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetRealTimeSeconds"), FVector2D(400, 300));
        auto* SetNow = C.MakeLocalVarSet(G, HubBP, TEXT("L_Now"), FVector2D(600, 0));
        C.ConnectExec(BrA, TEXT("then"), SetNow);
        C.Connect(TimeCall, TEXT("ReturnValue"), SetNow, TEXT("L_Now"));
        auto* GetNow = C.MakeLocalVarGet(G, HubBP, TEXT("L_Now"), FVector2D(600, 300));

        auto* GetCfgs = C.MakeSelfVarGet(G, TEXT("BoundConfigs"), FVector2D(600, 400));
        auto* LenCfgs = C.MakeArrayCall(G, TEXT("Array_Length"), FVector2D(800, 400));
        C.Connect(GetCfgs, TEXT("BoundConfigs"), LenCfgs, TEXT("TargetArray"));
        auto* GetLastCnt = C.MakeSelfVarGet(G, TEXT("LastBoundCfgCount"), FVector2D(800, 480));
        auto* NeqCnt = C.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("NotEqual_IntInt"), FVector2D(1000, 420));
        C.Connect(LenCfgs, TEXT("ReturnValue"), NeqCnt, TEXT("A"));
        C.Connect(GetLastCnt, TEXT("LastBoundCfgCount"), NeqCnt, TEXT("B"));

        auto* GetIgn = C.MakeSelfVarGet(G, TEXT("IgnoredAssetPtrs"), FVector2D(600, 560));
        auto* IgnLen = C.MakeMapCall(G, TEXT("Map_Length"), FVector2D(800, 560));
        C.Connect(GetIgn, TEXT("IgnoredAssetPtrs"), IgnLen, TEXT("TargetMap"));
        auto* GtLen = C.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Greater_IntInt"), FVector2D(1000, 560));
        C.Connect(IgnLen, TEXT("ReturnValue"), GtLen, TEXT("A"));
        C.SetDef(GtLen, TEXT("B"), TEXT("160"));

        auto* GetLastClr = C.MakeSelfVarGet(G, TEXT("LastIgnoreClearTime"), FVector2D(600, 660));
        auto* SubT = C.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Subtract_DoubleDouble"), FVector2D(800, 640));
        C.Connect(GetNow, TEXT("L_Now"), SubT, TEXT("A"));
        C.Connect(GetLastClr, TEXT("LastIgnoreClearTime"), SubT, TEXT("B"));
        auto* GeT = C.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("GreaterEqual_DoubleDouble"), FVector2D(1000, 640));
        C.Connect(SubT, TEXT("ReturnValue"), GeT, TEXT("A"));
        C.SetDef(GeT, TEXT("B"), TEXT("30.0"));
        auto* WrapT = C.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Less_DoubleDouble"), FVector2D(1000, 720));
        C.Connect(GetNow, TEXT("L_Now"), WrapT, TEXT("A"));
        C.Connect(GetLastClr, TEXT("LastIgnoreClearTime"), WrapT, TEXT("B"));

        auto* OrClr = C.MakeBoolOp(G, TEXT("BooleanOR"), 4, FVector2D(1200, 500));
        C.Connect(NeqCnt, TEXT("ReturnValue"), OrClr, TEXT("A"));
        C.Connect(GtLen, TEXT("ReturnValue"), OrClr, TEXT("B"));
        C.Connect(GeT, TEXT("ReturnValue"), OrClr, TEXT("C"));
        C.Connect(WrapT, TEXT("ReturnValue"), OrClr, TEXT("D"));

        auto* BrClr = C.MakeBranch(G, FVector2D(820, 0));
        C.ConnectThen(SetNow, BrClr);
        C.Connect(OrClr, TEXT("ReturnValue"), BrClr, TEXT("Condition"));

        auto* ClrIgn = C.MakeMapCall(G, TEXT("Map_Clear"), FVector2D(1040, -200));
        C.ConnectExec(BrClr, TEXT("then"), ClrIgn);
        C.Connect(GetIgn, TEXT("IgnoredAssetPtrs"), ClrIgn, TEXT("TargetMap"));
        auto* SetCnt = C.MakeSelfVarSet(G, TEXT("LastBoundCfgCount"), FVector2D(1260, -200));
        C.ConnectThen(ClrIgn, SetCnt);
        C.Connect(LenCfgs, TEXT("ReturnValue"), SetCnt, TEXT("LastBoundCfgCount"));
        auto* SetClrT = C.MakeSelfVarSet(G, TEXT("LastIgnoreClearTime"), FVector2D(1480, -200));
        C.ConnectThen(SetCnt, SetClrT);
        C.Connect(GetNow, TEXT("L_Now"), SetClrT, TEXT("LastIgnoreClearTime"));

        // --- 2. components (cached once; pure getter would re-run per loop iteration) ---
        auto* GetComps = C.MakeCall(G, AActor::StaticClass(), TEXT("K2_GetComponentsByClass"), FVector2D(1500, 160));
        C.ConnectPins(ActorPin, C.Pin(GetComps, UEdGraphSchema_K2::PN_Self, EGPD_Input));
        C.SetDefObj(GetComps, TEXT("ComponentClass"), USkinnedMeshComponent::StaticClass());
        auto* SetComps = C.MakeLocalVarSet(G, HubBP, TEXT("L_Comps"), FVector2D(1720, 0));
        C.ConnectThen(SetClrT, SetComps);
        C.ConnectExec(BrClr, TEXT("else"), SetComps);
        C.Connect(GetComps, TEXT("ReturnValue"), SetComps, TEXT("L_Comps"));
        auto* GetLComps = C.MakeLocalVarGet(G, HubBP, TEXT("L_Comps"), FVector2D(1760, 160));

        auto* FE = C.MakeMacro(G, TEXT("ForEachLoop"), FVector2D(1960, 0));
        C.ConnectThen(SetComps, FE);
        C.Connect(GetLComps, TEXT("L_Comps"), FE, TEXT("Array"));

        auto* CastSk = C.MakeCast(G, USkinnedMeshComponent::StaticClass(), FVector2D(2200, 0));
        C.ConnectExec(FE, TEXT("LoopBody"), CastSk);
        C.Connect(FE, TEXT("Array Element"), CastSk, TEXT("Object"));
        UEdGraphPin* MeshPin = CastSk->GetCastResultPin();

        // L_Asset = Mesh->GetSkinnedAsset()
        auto* GetSk = C.MakeCall(G, USkinnedMeshComponent::StaticClass(), TEXT("GetSkinnedAsset"), FVector2D(2400, 160));
        C.ConnectPins(MeshPin, C.Pin(GetSk, UEdGraphSchema_K2::PN_Self, EGPD_Input));
        auto* SetAsset = C.MakeLocalVarSet(G, HubBP, TEXT("L_Asset"), FVector2D(2460, 0));
        C.ConnectThen(CastSk, SetAsset);
        C.Connect(GetSk, TEXT("ReturnValue"), SetAsset, TEXT("L_Asset"));
        auto* GetAsset = C.MakeLocalVarGet(G, HubBP, TEXT("L_Asset"), FVector2D(2460, 160));

        // asset valid? (sequential branches: never evaluate map ops on a null key)
        auto* ValidAs = C.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(2680, 160));
        C.Connect(GetAsset, TEXT("L_Asset"), ValidAs, TEXT("Object"));
        auto* BrAs = C.MakeBranch(G, FVector2D(2700, 0));
        C.ConnectThen(SetAsset, BrAs);
        C.Connect(ValidAs, TEXT("ReturnValue"), BrAs, TEXT("Condition"));

        // known vanilla asset pointer? -> skip (O(1))
        auto* IgnCont = C.MakeMapCall(G, TEXT("Map_Contains"), FVector2D(2900, 160));
        C.Connect(GetIgn, TEXT("IgnoredAssetPtrs"), IgnCont, TEXT("TargetMap"));
        C.Connect(GetAsset, TEXT("L_Asset"), IgnCont, TEXT("Key"));
        auto* BrIgn = C.MakeBranch(G, FVector2D(2940, 0));
        C.ConnectExec(BrAs, TEXT("then"), BrIgn);
        C.Connect(IgnCont, TEXT("ReturnValue"), BrIgn, TEXT("Condition"));

        // already tracked? -> skip (ReconcileTrackedMeshes handles asset swaps / visibility / enforcement)
        auto* GetTM = C.MakeSelfVarGet(G, TEXT("TrackedMeshes"), FVector2D(3000, 260));
        auto* TMCont = C.MakeArrayCall(G, TEXT("Array_Contains"), FVector2D(3160, 260));
        C.Connect(GetTM, TEXT("TrackedMeshes"), TMCont, TEXT("TargetArray"));
        C.ConnectPins(MeshPin, C.Pin(TMCont, TEXT("ItemToFind"), EGPD_Input));
        auto* BrTr = C.MakeBranch(G, FVector2D(3180, 0));
        C.ConnectExec(BrIgn, TEXT("else"), BrTr);
        C.Connect(TMCont, TEXT("ReturnValue"), BrTr, TEXT("Condition"));

        // slow path (first sighting of this asset): original V5.1 name-based resolution / auto-register
        auto* Resolve = C.MakeSelfCall(G, TEXT("ResolveModIndexForMesh"), FVector2D(3420, 0));
        C.ConnectExec(BrTr, TEXT("else"), Resolve);
        C.ConnectPins(MeshPin, C.Pin(Resolve, TEXT("TargetMesh"), EGPD_Input));
        auto* SetIdx = C.MakeLocalVarSet(G, HubBP, TEXT("L_ModIdx"), FVector2D(3680, 0));
        C.ConnectThen(Resolve, SetIdx);
        C.Connect(Resolve, TEXT("OutModIndex"), SetIdx, TEXT("L_ModIdx"));
        auto* GetIdx = C.MakeLocalVarGet(G, HubBP, TEXT("L_ModIdx"), FVector2D(3680, 160));
        auto* Ge0 = C.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("GreaterEqual_IntInt"), FVector2D(3880, 160));
        C.Connect(GetIdx, TEXT("L_ModIdx"), Ge0, TEXT("A"));
        C.SetDef(Ge0, TEXT("B"), TEXT("0"));
        auto* BrMod = C.MakeBranch(G, FVector2D(3920, 0));
        C.ConnectThen(SetIdx, BrMod);
        C.Connect(Ge0, TEXT("ReturnValue"), BrMod, TEXT("Condition"));

        // not a mod mesh -> remember pointer
        auto* IgnAdd = C.MakeMapCall(G, TEXT("Map_Add"), FVector2D(4180, 260));
        C.ConnectExec(BrMod, TEXT("else"), IgnAdd);
        C.Connect(GetIgn, TEXT("IgnoredAssetPtrs"), IgnAdd, TEXT("TargetMap"));
        C.Connect(GetAsset, TEXT("L_Asset"), IgnAdd, TEXT("Key"));
        C.SetDef(IgnAdd, TEXT("Value"), TEXT("1"));

        // mod mesh -> Track, then showcase registration (IsShowcaseActor now only evaluated for real mod meshes)
        auto* Track = C.MakeSelfCall(G, TEXT("TrackMeshForMod"), FVector2D(4180, 0));
        C.ConnectExec(BrMod, TEXT("then"), Track);
        C.ConnectPins(MeshPin, C.Pin(Track, TEXT("TargetMesh"), EGPD_Input));
        C.Connect(GetIdx, TEXT("L_ModIdx"), Track, TEXT("ModIndex"));

        auto* IsShow = C.MakeSelfCall(G, TEXT("IsShowcaseActor"), FVector2D(4440, 0));
        C.ConnectThen(Track, IsShow);
        C.ConnectPins(ActorPin, C.Pin(IsShow, TEXT("TargetActor"), EGPD_Input));
        C.SetDef(IsShow, TEXT("bIncludeUntaggedSkeletal"), TEXT("false"));

        auto* CurPawn = C.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetPlayerPawn"), FVector2D(4440, 200));
        C.SetDef(CurPawn, TEXT("PlayerIndex"), TEXT("0"));
        auto* NeqPawn = C.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("NotEqual_ObjectObject"), FVector2D(4660, 200));
        C.ConnectPins(ActorPin, C.Pin(NeqPawn, TEXT("A"), EGPD_Input));
        C.Connect(CurPawn, TEXT("ReturnValue"), NeqPawn, TEXT("B"));
        auto* AndShow = C.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(4860, 140));
        C.Connect(NeqPawn, TEXT("ReturnValue"), AndShow, TEXT("A"));
        C.Connect(IsShow, TEXT("bIsShowcase"), AndShow, TEXT("B"));

        auto* BrShow = C.MakeBranch(G, FVector2D(4900, 0));
        C.ConnectThen(IsShow, BrShow);
        C.Connect(AndShow, TEXT("ReturnValue"), BrShow, TEXT("Condition"));
        auto* RegShow = C.MakeSelfCall(G, TEXT("RegisterShowcaseMesh"), FVector2D(5140, 0));
        C.ConnectExec(BrShow, TEXT("then"), RegShow);
        C.ConnectPins(MeshPin, C.Pin(RegShow, TEXT("TargetMesh"), EGPD_Input));
    }

    static int32 CountNodesCalling(UBlueprint* BP, FName Fn)
    {
        int32 N = 0;
        TArray<UEdGraph*> All;
        BP->GetAllGraphs(All);
        for (UEdGraph* G : All)
        {
            if (!G) continue;
            for (UEdGraphNode* Node : G->Nodes)
            {
                if (UK2Node_CallFunction* CF = Cast<UK2Node_CallFunction>(Node))
                {
                    if (CF->FunctionReference.GetMemberName() == Fn) ++N;
                }
            }
        }
        return N;
    }
}

int32 UModHubV7Commandlet::Main(const FString& Params)
{
    using namespace ModHubV7;

    FAssetRegistryModule& ARM = FModuleManager::LoadModuleChecked<FAssetRegistryModule>(TEXT("AssetRegistry"));
    ARM.Get().SearchAllAssets(true);

    auto LoadBP = [](const TCHAR* ObjectPath) -> UBlueprint*
    {
        return Cast<UBlueprint>(StaticLoadObject(UBlueprint::StaticClass(), nullptr, ObjectPath));
    };

    UBlueprint* HubBP = LoadBP(TEXT("/Game/ModHub/Core/WBP_ModHub.WBP_ModHub"));
    UBlueprint* BridgeBP = LoadBP(TEXT("/Game/ModHub/Core/ABP_ModBridge.ABP_ModBridge"));
    UBlueprint* ActorBP = LoadBP(TEXT("/Game/ModHub/Core/BP_ModHubActor.BP_ModHubActor"));
    if (!HubBP || !BridgeBP || !ActorBP)
    {
        UE_LOG(LogModHubV6, Error, TEXT("V7: failed loading ModHub Blueprints"));
        return 1;
    }

    // Safety: V7 must start from the clean V5.1 graphs (no V6 native-pool functions present).
    if (FBlueprintEditorUtils::FindNewVariableIndex(HubBP, TEXT("CachedRoleMgr")) != INDEX_NONE)
    {
        UE_LOG(LogModHubV6, Error, TEXT("V7: WBP_ModHub already contains V6 native-pool members; restore V5.1 assets first"));
        return 2;
    }

    FBPContext Ctx;
    Ctx.EnsureMemberVar(HubBP, TEXT("IgnoredAssetPtrs"), FBPContext::ObjectIntMapType(USkinnedAsset::StaticClass()));
    Ctx.EnsureMemberVar(HubBP, TEXT("LastBoundCfgCount"), FBPContext::IntType(), TEXT("-1"));
    Ctx.EnsureMemberVar(HubBP, TEXT("LastIgnoreClearTime"), FBPContext::DoubleType(), TEXT("-100.0"));
    if (!Ctx.bOk) return 3;
    FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(HubBP);
    FKismetEditorUtilities::CompileBlueprint(HubBP, EBlueprintCompileOptions::SkipGarbageCollection);

    Build_ProcessSingleActorForMods(Ctx, HubBP);
    if (!Ctx.bOk) return 4;

    if (!Ctx.CompileBlueprintChecked(HubBP)) return 5;
    if (!Ctx.CompileBlueprintChecked(BridgeBP)) return 6;
    if (!Ctx.CompileBlueprintChecked(ActorBP)) return 7;
    if (!Ctx.CompileBlueprintChecked(HubBP)) return 8;

    UE_LOG(LogModHubV6, Display, TEXT("V7: ResolveModIndexForMesh call sites=%d, IsShowcaseActor call sites=%d"),
        CountNodesCalling(HubBP, TEXT("ResolveModIndexForMesh")), CountNodesCalling(HubBP, TEXT("IsShowcaseActor")));

    if (!Ctx.SaveObjectPackage(HubBP)) return 9;
    UE_LOG(LogModHubV6, Display, TEXT("ModHub V7 hot-path patch applied, compiled (0 errors/warnings), and saved."));
    return 0;
}

