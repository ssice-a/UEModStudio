#include "ModHubFixCommandlet.h"

#include "Animation/AnimBlueprint.h"
#include "AssetRegistry/AssetRegistryModule.h"
#include "Blueprint/UserWidget.h"
#include "Blueprint/WidgetBlueprintLibrary.h"
#include "Components/PrimitiveComponent.h"
#include "Components/SceneComponent.h"
#include "Components/SkeletalMeshComponent.h"
#include "Components/SkinnedMeshComponent.h"
#include "EdGraph/EdGraph.h"
#include "EdGraph/EdGraphNode.h"
#include "EdGraph/EdGraphPin.h"
#include "EdGraphSchema_K2.h"
#include "GameFramework/Actor.h"
#include "GameFramework/Pawn.h"
#include "GameFramework/PlayerController.h"
#include "K2Node_CallArrayFunction.h"
#include "K2Node_CallFunction.h"
#include "K2Node_CommutativeAssociativeBinaryOperator.h"
#include "K2Node_DynamicCast.h"
#include "K2Node_Event.h"
#include "K2Node_ExecutionSequence.h"
#include "K2Node_FunctionEntry.h"
#include "K2Node_FunctionResult.h"
#include "K2Node_IfThenElse.h"
#include "K2Node_MacroInstance.h"
#include "K2Node_Self.h"
#include "K2Node_VariableGet.h"
#include "K2Node_VariableSet.h"
#include "Kismet/GameplayStatics.h"
#include "Kismet/KismetArrayLibrary.h"
#include "Kismet/KismetMathLibrary.h"
#include "Kismet/KismetSystemLibrary.h"
#include "Kismet2/BlueprintEditorUtils.h"
#include "Kismet2/CompilerResultsLog.h"
#include "Kismet2/KismetEditorUtilities.h"
#include "Misc/FileHelper.h"
#include "Misc/PackageName.h"
#include "UObject/SavePackage.h"
#include "WidgetBlueprint.h"

DEFINE_LOG_CATEGORY_STATIC(LogModHubFix, Log, All);

namespace ModHubFixInternal
{
	static FString PinTypeToString(const FEdGraphPinType& T)
	{
		return FString::Printf(
			TEXT("Cat=%s SubCat=%s SubObj=%s Container=%d"),
			*T.PinCategory.ToString(),
			*T.PinSubCategory.ToString(),
			T.PinSubCategoryObject.IsValid() ? *T.PinSubCategoryObject->GetPathName() : TEXT("None"),
			static_cast<int32>(T.ContainerType));
	}

	static FString DumpBlueprintDetails(UBlueprint* BP, const TArray<FName>& TargetGraphs)
	{
		FString Out;
		if (!BP)
		{
			return Out;
		}
		Out += FString::Printf(TEXT("=== BLUEPRINT: %s (Class=%s, Parent=%s) ===\n"),
			*BP->GetPathName(),
			*BP->GetClass()->GetName(),
			BP->ParentClass ? *BP->ParentClass->GetPathName() : TEXT("None"));

		Out += TEXT("  [VARIABLES]\n");
		for (const FBPVariableDescription& V : BP->NewVariables)
		{
			Out += FString::Printf(TEXT("    VAR %s | %s | Def='%s'\n"),
				*V.VarName.ToString(),
				*PinTypeToString(V.VarType),
				*V.DefaultValue);
		}

		TArray<UEdGraph*> AllGraphs;
		BP->GetAllGraphs(AllGraphs);
		for (UEdGraph* G : AllGraphs)
		{
			if (!G)
			{
				continue;
			}
			if (TargetGraphs.Num() > 0 && !TargetGraphs.Contains(G->GetFName()))
			{
				continue;
			}
			Out += FString::Printf(TEXT("  [GRAPH %s] (%d nodes)\n"), *G->GetName(), G->Nodes.Num());
			for (int32 i = 0; i < G->Nodes.Num(); ++i)
			{
				UEdGraphNode* N = G->Nodes[i];
				if (!N)
				{
					continue;
				}
				FString Extra;
				if (const UK2Node_CallFunction* CF = Cast<UK2Node_CallFunction>(N))
				{
					UClass* Parent = CF->FunctionReference.GetMemberParentClass();
					Extra = FString::Printf(TEXT(" Fn=%s.%s"),
						Parent ? *Parent->GetName() : TEXT("Self"),
						*CF->FunctionReference.GetMemberName().ToString());
				}
				else if (const UK2Node_Variable* VN = Cast<UK2Node_Variable>(N))
				{
					Extra = FString::Printf(TEXT(" Var=%s SelfCtx=%d"),
						*VN->VariableReference.GetMemberName().ToString(),
						VN->VariableReference.IsSelfContext() ? 1 : 0);
				}
				else if (const UK2Node_DynamicCast* DC = Cast<UK2Node_DynamicCast>(N))
				{
					Extra = FString::Printf(TEXT(" TargetType=%s"),
						DC->TargetType ? *DC->TargetType->GetPathName() : TEXT("None"));
				}
				else if (const UK2Node_Event* EN = Cast<UK2Node_Event>(N))
				{
					Extra = FString::Printf(TEXT(" Event=%s Custom=%s"),
						*EN->EventReference.GetMemberName().ToString(),
						EN->CustomFunctionName.ToString().IsEmpty() ? TEXT("") : *EN->CustomFunctionName.ToString());
				}
				else if (const UK2Node_MacroInstance* MI = Cast<UK2Node_MacroInstance>(N))
				{
					Extra = FString::Printf(TEXT(" Macro=%s"),
						MI->GetMacroGraph() ? *MI->GetMacroGraph()->GetPathName() : TEXT("None"));
				}
				Out += FString::Printf(TEXT("    [%d] %s (%s)%s Pos=(%d,%d)\n"),
					i, *N->GetName(), *N->GetClass()->GetName(), *Extra, N->NodePosX, N->NodePosY);
				for (const UEdGraphPin* P : N->Pins)
				{
					if (!P) continue;
					FString Links;
					for (const UEdGraphPin* L : P->LinkedTo)
					{
						if (L && L->GetOwningNode())
						{
							const int32 LIdx = G->Nodes.IndexOfByKey(L->GetOwningNode());
							Links += FString::Printf(TEXT(" [%d].%s"), LIdx, *L->PinName.ToString());
						}
					}
					Out += FString::Printf(TEXT("      %s PinName='%s' (%s) def='%s' obj=%s%s\n"),
						P->Direction == EGPD_Input ? TEXT("IN ") : TEXT("OUT"),
						*P->PinName.ToString(),
						*P->PinType.PinCategory.ToString(),
						*P->DefaultValue,
						P->DefaultObject ? *P->DefaultObject->GetName() : TEXT("None"),
						*Links);
				}
			}
		}
		return Out;
	}

	struct FBPFixContext
	{
		bool bFailed = false;
		UEdGraph* ForEachMacroGraph = nullptr;

		void Fail(const FString& Msg)
		{
			UE_LOG(LogModHubFix, Error, TEXT("%s"), *Msg);
			bFailed = true;
		}

		UEdGraph* FindGraphChecked(UBlueprint* BP, const FName GraphName)
		{
			TArray<UEdGraph*> AllGraphs;
			BP->GetAllGraphs(AllGraphs);
			for (UEdGraph* G : AllGraphs)
			{
				if (G && G->GetFName() == GraphName)
				{
					return G;
				}
			}
			Fail(FString::Printf(TEXT("Missing graph '%s' in %s"), *GraphName.ToString(), *BP->GetName()));
			return nullptr;
		}

		template <typename TNode>
		TNode* GetNodeAt(UEdGraph* G, int32 Index, const TCHAR* Desc)
		{
			if (!G || !G->Nodes.IsValidIndex(Index))
			{
				Fail(FString::Printf(TEXT("Graph %s missing node[%d] (%s)"), G ? *G->GetName() : TEXT("null"), Index, Desc));
				return nullptr;
			}
			TNode* Casted = Cast<TNode>(G->Nodes[Index]);
			if (!Casted)
			{
				Fail(FString::Printf(TEXT("Graph %s node[%d] (%s) wrong type %s"),
					*G->GetName(), Index, Desc, *G->Nodes[Index]->GetClass()->GetName()));
				return nullptr;
			}
			return Casted;
		}

		UK2Node_CallFunction* GetCallNodeAt(UEdGraph* G, int32 Index, FName ExpectedMember)
		{
			UK2Node_CallFunction* Node = GetNodeAt<UK2Node_CallFunction>(G, Index, *ExpectedMember.ToString());
			if (Node && Node->FunctionReference.GetMemberName() != ExpectedMember)
			{
				Fail(FString::Printf(TEXT("Graph %s node[%d] expected Fn=%s got %s"),
					*G->GetName(), Index, *ExpectedMember.ToString(), *Node->FunctionReference.GetMemberName().ToString()));
				return nullptr;
			}
			return Node;
		}

		UK2Node_Variable* GetVarNodeAt(UEdGraph* G, int32 Index, FName ExpectedVar)
		{
			UK2Node_Variable* Node = GetNodeAt<UK2Node_Variable>(G, Index, *ExpectedVar.ToString());
			if (Node && Node->VariableReference.GetMemberName() != ExpectedVar)
			{
				Fail(FString::Printf(TEXT("Graph %s node[%d] expected Var=%s got %s"),
					*G->GetName(), Index, *ExpectedVar.ToString(), *Node->VariableReference.GetMemberName().ToString()));
				return nullptr;
			}
			return Node;
		}

		UEdGraphPin* Pin(UEdGraphNode* Node, FName PinName, EEdGraphPinDirection Dir = EGPD_MAX)
		{
			if (!Node)
			{
				Fail(FString::Printf(TEXT("Pin('%s') on null node"), *PinName.ToString()));
				return nullptr;
			}
			UEdGraphPin* Found = Node->FindPin(PinName, Dir);
			if (!Found)
			{
				Fail(FString::Printf(TEXT("Missing pin '%s' on node %s"), *PinName.ToString(), *Node->GetName()));
			}
			return Found;
		}

		bool Connect(UEdGraphPin* OutPin, UEdGraphPin* InPin)
		{
			if (!OutPin || !InPin)
			{
				Fail(TEXT("Connect called with null pin"));
				return false;
			}
			const UEdGraphSchema_K2* K2 = GetDefault<UEdGraphSchema_K2>();
			if (!K2->TryCreateConnection(OutPin, InPin))
			{
				Fail(FString::Printf(TEXT("Failed TryCreateConnection %s.%s -> %s.%s"),
					*OutPin->GetOwningNode()->GetName(), *OutPin->PinName.ToString(),
					*InPin->GetOwningNode()->GetName(), *InPin->PinName.ToString()));
				return false;
			}
			return true;
		}

		void SetDef(UEdGraphPin* TargetPin, const FString& Value)
		{
			if (!TargetPin)
			{
				Fail(FString::Printf(TEXT("SetDef('%s') on null pin"), *Value));
				return;
			}
			const UEdGraphSchema_K2* K2 = GetDefault<UEdGraphSchema_K2>();
			K2->TrySetDefaultValue(*TargetPin, Value);
		}

		void SetDefObj(UEdGraphPin* TargetPin, UObject* Obj)
		{
			if (!TargetPin)
			{
				Fail(TEXT("SetDefObj on null pin"));
				return;
			}
			const UEdGraphSchema_K2* K2 = GetDefault<UEdGraphSchema_K2>();
			K2->TrySetDefaultObject(*TargetPin, Obj);
		}

		UK2Node_CallFunction* MakeCall(UEdGraph* G, UClass* OwnerClass, FName FuncName, FVector2D Pos)
		{
			UFunction* Fn = OwnerClass ? OwnerClass->FindFunctionByName(FuncName) : nullptr;
			if (!Fn)
			{
				Fail(FString::Printf(TEXT("Missing UFunction %s.%s"),
					OwnerClass ? *OwnerClass->GetName() : TEXT("null"), *FuncName.ToString()));
				return nullptr;
			}
			FGraphNodeCreator<UK2Node_CallFunction> Creator(*G);
			UK2Node_CallFunction* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			N->SetFromFunction(Fn);
			Creator.Finalize();
			return N;
		}

		UK2Node_CallFunction* MakeSelfCall(UEdGraph* G, UBlueprint* BP, FName FuncName, FVector2D Pos)
		{
			UClass* C = BP->SkeletonGeneratedClass ? BP->SkeletonGeneratedClass : BP->GeneratedClass;
			UFunction* Fn = C ? C->FindFunctionByName(FuncName) : nullptr;
			if (!Fn && BP->GeneratedClass)
			{
				Fn = BP->GeneratedClass->FindFunctionByName(FuncName);
			}
			if (!Fn)
			{
				Fail(FString::Printf(TEXT("Missing self UFunction %s on %s"), *FuncName.ToString(), *BP->GetName()));
				return nullptr;
			}
			FGraphNodeCreator<UK2Node_CallFunction> Creator(*G);
			UK2Node_CallFunction* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			N->SetFromFunction(Fn);
			Creator.Finalize();
			return N;
		}

		UK2Node_CallArrayFunction* MakeArrayCall(UEdGraph* G, FName FuncName, FVector2D Pos)
		{
			UFunction* Fn = UKismetArrayLibrary::StaticClass()->FindFunctionByName(FuncName);
			if (!Fn)
			{
				Fail(FString::Printf(TEXT("Missing UKismetArrayLibrary.%s"), *FuncName.ToString()));
				return nullptr;
			}
			FGraphNodeCreator<UK2Node_CallArrayFunction> Creator(*G);
			UK2Node_CallArrayFunction* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			N->SetFromFunction(Fn);
			Creator.Finalize();
			return N;
		}

		UK2Node_CommutativeAssociativeBinaryOperator* MakeBoolOp(UEdGraph* G, FName FuncName, int32 NumInputs, FVector2D Pos)
		{
			UFunction* Fn = UKismetMathLibrary::StaticClass()->FindFunctionByName(FuncName);
			if (!Fn)
			{
				Fail(FString::Printf(TEXT("Missing UKismetMathLibrary.%s"), *FuncName.ToString()));
				return nullptr;
			}
			FGraphNodeCreator<UK2Node_CommutativeAssociativeBinaryOperator> Creator(*G);
			UK2Node_CommutativeAssociativeBinaryOperator* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			N->SetFromFunction(Fn);
			Creator.Finalize();
			for (int32 i = 2; i < NumInputs; ++i)
			{
				N->AddInputPin();
			}
			return N;
		}

		UK2Node_VariableGet* MakeSelfVarGet(UEdGraph* G, UBlueprint* BP, FName VarName, FVector2D Pos)
		{
			UClass* C = BP->SkeletonGeneratedClass ? BP->SkeletonGeneratedClass : BP->GeneratedClass;
			FProperty* Prop = C ? C->FindPropertyByName(VarName) : nullptr;
			if (!Prop)
			{
				Fail(FString::Printf(TEXT("Missing property '%s' on %s"), *VarName.ToString(), *BP->GetName()));
				return nullptr;
			}
			FGraphNodeCreator<UK2Node_VariableGet> Creator(*G);
			UK2Node_VariableGet* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			N->SetFromProperty(Prop, true, nullptr);
			Creator.Finalize();
			return N;
		}

		UK2Node_VariableGet* MakeExternalVarGet(UEdGraph* G, UClass* OwnerClass, FName VarName, FVector2D Pos)
		{
			FProperty* Prop = OwnerClass ? OwnerClass->FindPropertyByName(VarName) : nullptr;
			if (!Prop)
			{
				Fail(FString::Printf(TEXT("Missing external property %s.%s"),
					OwnerClass ? *OwnerClass->GetName() : TEXT("null"), *VarName.ToString()));
				return nullptr;
			}
			FGraphNodeCreator<UK2Node_VariableGet> Creator(*G);
			UK2Node_VariableGet* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			N->SetFromProperty(Prop, false, OwnerClass);
			Creator.Finalize();
			return N;
		}

		UK2Node_VariableSet* MakeSelfVarSet(UEdGraph* G, UBlueprint* BP, FName VarName, FVector2D Pos)
		{
			UClass* C = BP->SkeletonGeneratedClass ? BP->SkeletonGeneratedClass : BP->GeneratedClass;
			FProperty* Prop = C ? C->FindPropertyByName(VarName) : nullptr;
			if (!Prop)
			{
				Fail(FString::Printf(TEXT("Missing property '%s' for Set on %s"), *VarName.ToString(), *BP->GetName()));
				return nullptr;
			}
			FGraphNodeCreator<UK2Node_VariableSet> Creator(*G);
			UK2Node_VariableSet* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			N->SetFromProperty(Prop, true, nullptr);
			Creator.Finalize();
			return N;
		}

		UK2Node_VariableGet* MakeClonedVarGet(UEdGraph* G, const UK2Node_Variable* TemplateVar, FVector2D Pos)
		{
			if (!TemplateVar)
			{
				Fail(TEXT("MakeClonedVarGet called with null template"));
				return nullptr;
			}
			FGraphNodeCreator<UK2Node_VariableGet> Creator(*G);
			UK2Node_VariableGet* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			N->SelfContextInfo = TemplateVar->SelfContextInfo;
			N->VariableReference = TemplateVar->VariableReference;
			Creator.Finalize();
			return N;
		}

		UK2Node_VariableSet* MakeClonedVarSet(UEdGraph* G, const UK2Node_Variable* TemplateVar, FVector2D Pos)
		{
			if (!TemplateVar)
			{
				Fail(TEXT("MakeClonedVarSet called with null template"));
				return nullptr;
			}
			FGraphNodeCreator<UK2Node_VariableSet> Creator(*G);
			UK2Node_VariableSet* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			N->SelfContextInfo = TemplateVar->SelfContextInfo;
			N->VariableReference = TemplateVar->VariableReference;
			Creator.Finalize();
			return N;
		}

		UK2Node_IfThenElse* MakeBranch(UEdGraph* G, FVector2D Pos)
		{
			FGraphNodeCreator<UK2Node_IfThenElse> Creator(*G);
			UK2Node_IfThenElse* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			Creator.Finalize();
			return N;
		}

		UK2Node_ExecutionSequence* MakeSequence(UEdGraph* G, int32 NumOutputs, FVector2D Pos)
		{
			FGraphNodeCreator<UK2Node_ExecutionSequence> Creator(*G);
			UK2Node_ExecutionSequence* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			Creator.Finalize();
			for (int32 i = 2; i < NumOutputs; ++i)
			{
				N->AddInputPin();
			}
			return N;
		}

		UK2Node_DynamicCast* MakeDynamicCast(UEdGraph* G, UClass* TargetClass, FVector2D Pos)
		{
			FGraphNodeCreator<UK2Node_DynamicCast> Creator(*G);
			UK2Node_DynamicCast* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			N->TargetType = TargetClass;
			N->SetPurity(false);
			Creator.Finalize();
			return N;
		}

		UK2Node_MacroInstance* MakeForEach(UEdGraph* G, FVector2D Pos)
		{
			if (!ForEachMacroGraph)
			{
				Fail(TEXT("ForEachMacroGraph not cached"));
				return nullptr;
			}
			FGraphNodeCreator<UK2Node_MacroInstance> Creator(*G);
			UK2Node_MacroInstance* N = Creator.CreateNode(false);
			N->NodePosX = FMath::RoundToInt(Pos.X);
			N->NodePosY = FMath::RoundToInt(Pos.Y);
			N->SetMacroGraph(ForEachMacroGraph);
			Creator.Finalize();
			return N;
		}

		bool CompileBlueprintChecked(UBlueprint* BP)
		{
			FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(BP);
			FCompilerResultsLog Results;
			Results.bSilentMode = true;
			FKismetEditorUtilities::CompileBlueprint(BP, EBlueprintCompileOptions::None, &Results);
			for (const TSharedRef<FTokenizedMessage>& Msg : Results.Messages)
			{
				if (Msg->GetSeverity() == EMessageSeverity::Error || Msg->GetSeverity() == EMessageSeverity::Warning)
				{
					UE_LOG(LogModHubFix, Warning, TEXT("[Compile %s] %s"), *BP->GetName(), *Msg->ToText().ToString());
				}
			}
			if (Results.NumErrors > 0 || Results.NumWarnings > 0 || BP->Status == BS_Error)
			{
				Fail(FString::Printf(TEXT("Compile %s failed: Errors=%d Warnings=%d Status=%d"),
					*BP->GetName(), Results.NumErrors, Results.NumWarnings, static_cast<int32>(BP->Status)));
				return false;
			}
			UE_LOG(LogModHubFix, Display, TEXT("Compiled %s cleanly (0 errors, 0 warnings)"), *BP->GetName());
			return true;
		}

		bool SaveBP(UBlueprint* BP)
		{
			UPackage* Pkg = BP->GetOutermost();
			Pkg->SetDirtyFlag(true);
			const FString FilePath = FPackageName::LongPackageNameToFilename(
				Pkg->GetName(), FPackageName::GetAssetPackageExtension());
			FSavePackageArgs SaveArgs;
			SaveArgs.TopLevelFlags = RF_NoFlags;
			SaveArgs.Error = GError;
			if (!UPackage::SavePackage(Pkg, BP, *FilePath, SaveArgs))
			{
				Fail(FString::Printf(TEXT("Failed to save %s to %s"), *BP->GetName(), *FilePath));
				return false;
			}
			UE_LOG(LogModHubFix, Display, TEXT("Saved %s -> %s"), *BP->GetName(), *FilePath);
			return true;
		}
	};

	static FEdGraphPinType MakeClassPinType(UClass* MetaClass)
	{
		FEdGraphPinType T;
		T.PinCategory = UEdGraphSchema_K2::PC_Class;
		T.PinSubCategoryObject = MetaClass;
		return T;
	}

	static FEdGraphPinType MakeObjectPinType(UClass* ObjClass)
	{
		FEdGraphPinType T;
		T.PinCategory = UEdGraphSchema_K2::PC_Object;
		T.PinSubCategoryObject = ObjClass;
		return T;
	}

	static FEdGraphPinType MakeBoolPinType()
	{
		FEdGraphPinType T;
		T.PinCategory = UEdGraphSchema_K2::PC_Boolean;
		return T;
	}

	static FEdGraphPinType MakeIntPinType()
	{
		FEdGraphPinType T;
		T.PinCategory = UEdGraphSchema_K2::PC_Int;
		return T;
	}

	static FEdGraphPinType MakeDoublePinType()
	{
		FEdGraphPinType T;
		T.PinCategory = UEdGraphSchema_K2::PC_Real;
		T.PinSubCategory = UEdGraphSchema_K2::PC_Double;
		return T;
	}

	static bool PatchBridgeBlueprint(FBPFixContext& Ctx, UAnimBlueprint* BridgeBP)
	{
		UEdGraph* EG = Ctx.FindGraphChecked(BridgeBP, TEXT("EventGraph"));
		if (!EG) return false;

		auto* GetWidgets = Ctx.GetCallNodeAt(EG, 16, TEXT("GetAllWidgetsOfClass"));
		auto* BranchNoWidgets = Ctx.GetNodeAt<UK2Node_IfThenElse>(EG, 19, TEXT("BranchNoWidgets"));
		auto* GetPCInit = Ctx.GetCallNodeAt(EG, 20, TEXT("GetPlayerController"));
		auto* CreateW = Ctx.GetCallNodeAt(EG, 21, TEXT("Create"));
		auto* CastReuse = Ctx.GetNodeAt<UK2Node_DynamicCast>(EG, 26, TEXT("CastReuse"));
		auto* SetHubReuse = Ctx.GetVarNodeAt(EG, 27, TEXT("CachedModHub"));
		auto* BranchConfigValid = Ctx.GetNodeAt<UK2Node_IfThenElse>(EG, 30, TEXT("BranchConfigValid"));
		auto* GetHubTick = Ctx.GetVarNodeAt(EG, 63, TEXT("CachedModHub"));
		auto* BranchTickReady = Ctx.GetNodeAt<UK2Node_IfThenElse>(EG, 68, TEXT("BranchTickReady"));
		auto* BranchRecoverCond = Ctx.GetNodeAt<UK2Node_IfThenElse>(EG, 79, TEXT("BranchRecoverCond"));
		auto* BranchRevDiff = Ctx.GetNodeAt<UK2Node_IfThenElse>(EG, 82, TEXT("BranchRevDiff"));
		auto* SetRecoverTimer = Ctx.GetVarNodeAt(EG, 94, TEXT("LastBridgeWorldTime"));
		if (Ctx.bFailed) return false;

		// 1. GetAllWidgetsOfClass: search TopLevelOnly=false so viewport-evicted hubs are found and reattached.
		Ctx.SetDef(Ctx.Pin(GetWidgets, TEXT("TopLevelOnly"), EGPD_Input), TEXT("false"));

		// 2. Guard CreateWidget on [19].then with IsValid(GetPlayerController(0)).
		UEdGraphPin* BrNoWidgetsThen = BranchNoWidgets->GetThenPin();
		BrNoWidgetsThen->BreakAllPinLinks();
		auto* IsValidPCInit = Ctx.MakeCall(EG, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(1120, -240));
		auto* BrPCValidInit = Ctx.MakeBranch(EG, FVector2D(1160, -140));
		Ctx.Connect(Ctx.Pin(GetPCInit, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(IsValidPCInit, TEXT("Object")));
		Ctx.Connect(Ctx.Pin(IsValidPCInit, UEdGraphSchema_K2::PN_ReturnValue), BrPCValidInit->GetConditionPin());
		Ctx.Connect(BrNoWidgetsThen, Ctx.Pin(BrPCValidInit, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(BrPCValidInit->GetThenPin(), Ctx.Pin(CreateW, UEdGraphSchema_K2::PN_Execute));

		// 3. Reuse branch [27]: ensure existing WBP_ModHub is actually in Viewport; otherwise re-own and AddToViewport(9999).
		UEdGraphPin* SetReuseThen = Ctx.Pin(SetHubReuse, UEdGraphSchema_K2::PN_Then);
		SetReuseThen->BreakAllPinLinks();
		auto* IsInVPReuse = Ctx.MakeCall(EG, UUserWidget::StaticClass(), TEXT("IsInViewport"), FVector2D(1960, 220));
		auto* BrReuseInVP = Ctx.MakeBranch(EG, FVector2D(2060, 100));
		auto* IsValidPCReuse = Ctx.MakeCall(EG, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(1960, 320));
		auto* BrPCValidReuse = Ctx.MakeBranch(EG, FVector2D(2220, 220));
		auto* SetOwnerReuse = Ctx.MakeCall(EG, UUserWidget::StaticClass(), TEXT("SetOwningPlayer"), FVector2D(2240, 320));
		auto* AddVPReuse = Ctx.MakeCall(EG, UUserWidget::StaticClass(), TEXT("AddToViewport"), FVector2D(2440, 320));

		Ctx.Connect(CastReuse->GetCastResultPin(), Ctx.Pin(IsInVPReuse, UEdGraphSchema_K2::PN_Self));
		Ctx.Connect(Ctx.Pin(IsInVPReuse, UEdGraphSchema_K2::PN_ReturnValue), BrReuseInVP->GetConditionPin());
		Ctx.Connect(SetReuseThen, Ctx.Pin(BrReuseInVP, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(BrReuseInVP->GetThenPin(), Ctx.Pin(BranchConfigValid, UEdGraphSchema_K2::PN_Execute));

		Ctx.Connect(Ctx.Pin(GetPCInit, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(IsValidPCReuse, TEXT("Object")));
		Ctx.Connect(Ctx.Pin(IsValidPCReuse, UEdGraphSchema_K2::PN_ReturnValue), BrPCValidReuse->GetConditionPin());
		Ctx.Connect(BrReuseInVP->GetElsePin(), Ctx.Pin(BrPCValidReuse, UEdGraphSchema_K2::PN_Execute));

		Ctx.Connect(CastReuse->GetCastResultPin(), Ctx.Pin(SetOwnerReuse, UEdGraphSchema_K2::PN_Self));
		Ctx.Connect(Ctx.Pin(GetPCInit, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(SetOwnerReuse, TEXT("LocalPlayerController")));
		Ctx.Connect(BrPCValidReuse->GetThenPin(), Ctx.Pin(SetOwnerReuse, UEdGraphSchema_K2::PN_Execute));

		Ctx.Connect(CastReuse->GetCastResultPin(), Ctx.Pin(AddVPReuse, UEdGraphSchema_K2::PN_Self));
		Ctx.SetDef(Ctx.Pin(AddVPReuse, TEXT("ZOrder")), TEXT("9999"));
		Ctx.Connect(Ctx.Pin(SetOwnerReuse, UEdGraphSchema_K2::PN_Then), Ctx.Pin(AddVPReuse, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(AddVPReuse, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BranchConfigValid, UEdGraphSchema_K2::PN_Execute));

		// 4. Tick recovery check: verify CachedModHub->IsInViewport(); if evicted after teleport/RemoveAllViewportWidgets, jump to [79] recovery!
		UEdGraphPin* TickReadyThen = BranchTickReady->GetThenPin();
		TickReadyThen->BreakAllPinLinks();
		auto* TickIsInVP = Ctx.MakeCall(EG, UUserWidget::StaticClass(), TEXT("IsInViewport"), FVector2D(1280, 780));
		auto* BrTickInVP = Ctx.MakeBranch(EG, FVector2D(1560, 780));
		Ctx.Connect(Ctx.Pin(GetHubTick, TEXT("CachedModHub"), EGPD_Output), Ctx.Pin(TickIsInVP, UEdGraphSchema_K2::PN_Self));
		Ctx.Connect(Ctx.Pin(TickIsInVP, UEdGraphSchema_K2::PN_ReturnValue), BrTickInVP->GetConditionPin());
		Ctx.Connect(TickReadyThen, Ctx.Pin(BrTickInVP, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(BrTickInVP->GetThenPin(), Ctx.Pin(BranchRevDiff, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(BrTickInVP->GetElsePin(), Ctx.Pin(BranchRecoverCond, UEdGraphSchema_K2::PN_Execute));

		// 5. Speed recovery interval from 0.5s -> 0.25s cleanly.
		Ctx.SetDef(Ctx.Pin(SetRecoverTimer, TEXT("LastBridgeWorldTime"), EGPD_Input), TEXT("0.25"));

		if (Ctx.bFailed) return false;
		return Ctx.CompileBlueprintChecked(BridgeBP);
	}

	static bool CreateHubPhase1Decls(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		// 1. Cache ForEachLoop MacroGraph before building new graphs.
		UEdGraph* EnforceG = Ctx.FindGraphChecked(HubBP, TEXT("EnforceAllModStates"));
		if (!EnforceG) return false;
		auto* ExistingLoop = Ctx.GetNodeAt<UK2Node_MacroInstance>(EnforceG, 3, TEXT("ForEachLoopRef"));
		if (!ExistingLoop || !ExistingLoop->GetMacroGraph())
		{
			Ctx.Fail(TEXT("Could not locate ForEachLoop MacroGraph"));
			return false;
		}
		Ctx.ForEachMacroGraph = ExistingLoop->GetMacroGraph();

		auto EnsureVar = [&](const FName VarName, const FEdGraphPinType& Type, const FString& DefVal)
		{
			if (!FBlueprintEditorUtils::AddMemberVariable(HubBP, VarName, Type, DefVal))
			{
				Ctx.Fail(FString::Printf(TEXT("AddMemberVariable(%s) failed (already exists or invalid)"), *VarName.ToString()));
			}
		};

		EnsureVar(TEXT("CachedSkeletalMeshActorClass"), MakeClassPinType(AActor::StaticClass()), TEXT(""));
		EnsureVar(TEXT("CachedCharBaseClass"), MakeClassPinType(AActor::StaticClass()), TEXT(""));
		EnsureVar(TEXT("CachedInteractingPlotClass"), MakeClassPinType(AActor::StaticClass()), TEXT(""));
		EnsureVar(TEXT("PawnScanBudget"), MakeIntPinType(), TEXT("0"));
		EnsureVar(TEXT("LastPawnScanTime"), MakeDoublePinType(), TEXT("-10.0"));
		EnsureVar(TEXT("LastShowcaseEnforceTime"), MakeDoublePinType(), TEXT("-10.0"));
		EnsureVar(TEXT("bLastPawnHidden"), MakeBoolPinType(), TEXT("false"));
		EnsureVar(TEXT("bStoryWatchVis"), MakeBoolPinType(), TEXT("false"));
		EnsureVar(TEXT("LastStoryRescanTime"), MakeDoublePinType(), TEXT("-10.0"));
		if (Ctx.bFailed) return false;

		auto CreateHelperShell = [&](const FName GraphName,
			TArray<TPair<FName, FEdGraphPinType>> Inputs,
			TArray<TPair<FName, FEdGraphPinType>> Outputs) -> UEdGraph*
		{
			UEdGraph* G = FBlueprintEditorUtils::CreateNewGraph(
				HubBP, GraphName, UEdGraph::StaticClass(), UEdGraphSchema_K2::StaticClass());
			if (!G)
			{
				Ctx.Fail(FString::Printf(TEXT("CreateNewGraph(%s) failed"), *GraphName.ToString()));
				return nullptr;
			}
			FBlueprintEditorUtils::AddFunctionGraph<UClass>(HubBP, G, true, nullptr);

			UK2Node_FunctionEntry* Entry = nullptr;
			for (UEdGraphNode* N : G->Nodes)
			{
				Entry = Cast<UK2Node_FunctionEntry>(N);
				if (Entry) break;
			}
			if (!Entry)
			{
				Ctx.Fail(FString::Printf(TEXT("Missing FunctionEntry in %s"), *GraphName.ToString()));
				return nullptr;
			}
			for (const auto& P : Inputs)
			{
				Entry->CreateUserDefinedPin(P.Key, P.Value, EGPD_Output, false);
			}

			if (Outputs.Num() > 0)
			{
				FGraphNodeCreator<UK2Node_FunctionResult> ResCreator(*G);
				UK2Node_FunctionResult* Res = ResCreator.CreateNode(false);
				Res->NodePosX = 1200;
				Res->NodePosY = 0;
				ResCreator.Finalize();
				for (const auto& P : Outputs)
				{
					Res->CreateUserDefinedPin(P.Key, P.Value, EGPD_Input, false);
				}
			}
			return G;
		};

		CreateHelperShell(TEXT("IsShowcaseActor"),
			{
				{ TEXT("TargetActor"), MakeObjectPinType(AActor::StaticClass()) },
				{ TEXT("bIncludeUntaggedSkeletal"), MakeBoolPinType() }
			},
			{
				{ TEXT("bIsShowcase"), MakeBoolPinType() }
			});

		CreateHelperShell(TEXT("ScanShowcaseActorClass"),
			{
				{ TEXT("ActorClass"), MakeClassPinType(AActor::StaticClass()) },
				{ TEXT("ScanMode"), MakeIntPinType() }
			},
			{});

		CreateHelperShell(TEXT("EnforceVisibleTrackedMods"), {}, {});

		if (Ctx.bFailed) return false;
		return Ctx.CompileBlueprintChecked(HubBP);
	}

	static UK2Node_FunctionEntry* FindEntry(FBPFixContext& Ctx, UEdGraph* G)
	{
		for (UEdGraphNode* N : G->Nodes)
		{
			if (UK2Node_FunctionEntry* E = Cast<UK2Node_FunctionEntry>(N)) return E;
		}
		Ctx.Fail(FString::Printf(TEXT("Missing FunctionEntry in %s"), *G->GetName()));
		return nullptr;
	}

	static UK2Node_FunctionResult* FindResult(FBPFixContext& Ctx, UEdGraph* G)
	{
		for (UEdGraphNode* N : G->Nodes)
		{
			if (UK2Node_FunctionResult* R = Cast<UK2Node_FunctionResult>(N)) return R;
		}
		Ctx.Fail(FString::Printf(TEXT("Missing FunctionResult in %s"), *G->GetName()));
		return nullptr;
	}

	static bool PopulateIsShowcaseActor(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("IsShowcaseActor"));
		if (!G) return false;
		auto* Entry = FindEntry(Ctx, G);
		auto* Res = FindResult(Ctx, G);
		if (!Entry || !Res) return false;

		auto* IsValidTarget = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(220, 140));
		auto* BrValid = Ctx.MakeBranch(G, FVector2D(420, 0));
		auto* ResFalse = [&]() {
			FGraphNodeCreator<UK2Node_FunctionResult> Creator(*G);
			auto* R = Creator.CreateNode(false);
			R->NodePosX = 680;
			R->NodePosY = 220;
			Creator.Finalize();
			return R;
		}();

		Ctx.Connect(Ctx.Pin(Entry, TEXT("TargetActor")), Ctx.Pin(IsValidTarget, TEXT("Object")));
		Ctx.Connect(Ctx.Pin(IsValidTarget, UEdGraphSchema_K2::PN_ReturnValue), BrValid->GetConditionPin());
		Ctx.Connect(Ctx.Pin(Entry, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BrValid, UEdGraphSchema_K2::PN_Execute));
		Ctx.SetDef(Ctx.Pin(ResFalse, TEXT("bIsShowcase")), TEXT("false"));
		Ctx.Connect(BrValid->GetElsePin(), Ctx.Pin(ResFalse, UEdGraphSchema_K2::PN_Execute));

		auto* GetCls = Ctx.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetObjectClass"), FVector2D(520, -200));
		Ctx.Connect(Ctx.Pin(Entry, TEXT("TargetActor")), Ctx.Pin(GetCls, TEXT("Object")));

		auto BuildClassMatch = [&](FName VarName, float Y) -> UEdGraphPin*
		{
			auto* VG = Ctx.MakeSelfVarGet(G, HubBP, VarName, FVector2D(540, Y));
			auto* VC = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValidClass"), FVector2D(780, Y - 20));
			auto* Child = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("ClassIsChildOf"), FVector2D(780, Y + 60));
			auto* AndN = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(1040, Y));
			Ctx.Connect(Ctx.Pin(VG, VarName, EGPD_Output), Ctx.Pin(VC, TEXT("Class")));
			Ctx.Connect(Ctx.Pin(GetCls, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(Child, TEXT("TestClass")));
			Ctx.Connect(Ctx.Pin(VG, VarName, EGPD_Output), Ctx.Pin(Child, TEXT("ParentClass")));
			Ctx.Connect(Ctx.Pin(VC, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndN, TEXT("A")));
			Ctx.Connect(Ctx.Pin(Child, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndN, TEXT("B")));
			return Ctx.Pin(AndN, UEdGraphSchema_K2::PN_ReturnValue);
		};

		UEdGraphPin* MatchPresental = BuildClassMatch(TEXT("CachedPresentalRoleClass"), -320.f);
		UEdGraphPin* MatchSeqChar = BuildClassMatch(TEXT("CachedSeqCharClass"), -120.f);
		UEdGraphPin* MatchSkelBase = BuildClassMatch(TEXT("CachedSkeletalMeshActorClass"), 100.f);

		auto* HasTag = Ctx.MakeCall(G, AActor::StaticClass(), TEXT("ActorHasTag"), FVector2D(780, 260));
		Ctx.Connect(Ctx.Pin(Entry, TEXT("TargetActor")), Ctx.Pin(HasTag, UEdGraphSchema_K2::PN_Self));
		Ctx.SetDef(Ctx.Pin(HasTag, TEXT("Tag")), TEXT("SequencerActor"));

		auto* OrSkelFlag = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 2, FVector2D(1040, 240));
		Ctx.Connect(Ctx.Pin(Entry, TEXT("bIncludeUntaggedSkeletal")), Ctx.Pin(OrSkelFlag, TEXT("A")));
		Ctx.Connect(Ctx.Pin(HasTag, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrSkelFlag, TEXT("B")));

		auto* AndSkel = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(1240, 140));
		Ctx.Connect(MatchSkelBase, Ctx.Pin(AndSkel, TEXT("A")));
		Ctx.Connect(Ctx.Pin(OrSkelFlag, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndSkel, TEXT("B")));

		auto* OrFinal = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 3, FVector2D(1460, -80));
		Ctx.Connect(MatchPresental, Ctx.Pin(OrFinal, TEXT("A")));
		Ctx.Connect(MatchSeqChar, Ctx.Pin(OrFinal, TEXT("B")));
		Ctx.Connect(Ctx.Pin(AndSkel, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrFinal, TEXT("C")));

		Res->NodePosX = 1720;
		Res->NodePosY = 0;
		Ctx.Connect(BrValid->GetThenPin(), Ctx.Pin(Res, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(OrFinal, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(Res, TEXT("bIsShowcase")));
		return !Ctx.bFailed;
	}

	static bool PopulateScanShowcaseActorClass(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("ScanShowcaseActorClass"));
		if (!G) return false;
		auto* Entry = FindEntry(Ctx, G);
		if (!Entry) return false;

		auto* IsValidCls = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValidClass"), FVector2D(220, 140));
		auto* BrCls = Ctx.MakeBranch(G, FVector2D(440, 0));
		auto* GetAll = Ctx.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetAllActorsOfClass"), FVector2D(680, 0));
		auto* GetPawn = Ctx.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetPlayerPawn"), FVector2D(680, 180));
		auto* ActorLoop = Ctx.MakeForEach(G, FVector2D(980, 0));

		Ctx.Connect(Ctx.Pin(Entry, TEXT("ActorClass")), Ctx.Pin(IsValidCls, TEXT("Class")));
		Ctx.Connect(Ctx.Pin(IsValidCls, UEdGraphSchema_K2::PN_ReturnValue), BrCls->GetConditionPin());
		Ctx.Connect(Ctx.Pin(Entry, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BrCls, UEdGraphSchema_K2::PN_Execute));

		Ctx.Connect(Ctx.Pin(Entry, TEXT("ActorClass")), Ctx.Pin(GetAll, TEXT("ActorClass")));
		Ctx.Connect(BrCls->GetThenPin(), Ctx.Pin(GetAll, UEdGraphSchema_K2::PN_Execute));

		Ctx.Connect(Ctx.Pin(GetAll, UEdGraphSchema_K2::PN_Then), Ctx.Pin(ActorLoop, TEXT("Exec")));
		Ctx.Connect(Ctx.Pin(GetAll, TEXT("OutActors")), Ctx.Pin(ActorLoop, TEXT("Array")));

		// Inside ActorLoop: check IsValid(Actor) && Actor != CurPawn
		UEdGraphPin* ActorElem = Ctx.Pin(ActorLoop, TEXT("Array Element"));
		auto* IsValidAct = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(1260, 140));
		auto* NeqPawn = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("NotEqual_ObjectObject"), FVector2D(1260, 220));
		auto* AndAct = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(1480, 160));
		auto* BrActValid = Ctx.MakeBranch(G, FVector2D(1680, 0));

		Ctx.Connect(ActorElem, Ctx.Pin(IsValidAct, TEXT("Object")));
		Ctx.Connect(ActorElem, Ctx.Pin(NeqPawn, TEXT("A")));
		Ctx.Connect(Ctx.Pin(GetPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(NeqPawn, TEXT("B")));
		Ctx.Connect(Ctx.Pin(IsValidAct, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndAct, TEXT("A")));
		Ctx.Connect(Ctx.Pin(NeqPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndAct, TEXT("B")));
		Ctx.Connect(Ctx.Pin(AndAct, UEdGraphSchema_K2::PN_ReturnValue), BrActValid->GetConditionPin());
		Ctx.Connect(Ctx.Pin(ActorLoop, TEXT("LoopBody")), Ctx.Pin(BrActValid, UEdGraphSchema_K2::PN_Execute));

		// Actor visibility filter:
		// bScanActor = (ScanMode != 1) || (!Actor.bHidden) || Actor.ActorHasTag("SequencerActor")
		// (ScanMode 0 showcase & ScanMode 2 Plot/CharBase/InteractingPlotActor pre-register even while bHidden so Cutscene/Story actors apply on first visible frame)
		auto* EqMode0 = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("EqualEqual_IntInt"), FVector2D(1680, 220));
		Ctx.Connect(Ctx.Pin(Entry, TEXT("ScanMode")), Ctx.Pin(EqMode0, TEXT("A")));
		Ctx.SetDef(Ctx.Pin(EqMode0, TEXT("B")), TEXT("0"));

		auto* GetHidden = Ctx.MakeExternalVarGet(G, AActor::StaticClass(), TEXT("bHidden"), FVector2D(1680, 320));
		auto* NotHidden = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Not_PreBool"), FVector2D(1860, 320));
		Ctx.Connect(ActorElem, Ctx.Pin(GetHidden, UEdGraphSchema_K2::PN_Self));
		Ctx.Connect(Ctx.Pin(GetHidden, TEXT("bHidden"), EGPD_Output), Ctx.Pin(NotHidden, TEXT("A")));

		auto* EqMode1 = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("EqualEqual_IntInt"), FVector2D(1680, 420));
		Ctx.Connect(Ctx.Pin(Entry, TEXT("ScanMode")), Ctx.Pin(EqMode1, TEXT("A")));
		Ctx.SetDef(Ctx.Pin(EqMode1, TEXT("B")), TEXT("1"));

		auto* NotMode1 = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Not_PreBool"), FVector2D(1860, 220));
		Ctx.Connect(Ctx.Pin(EqMode1, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(NotMode1, TEXT("A")));

		auto* HasSeqTag = Ctx.MakeCall(G, AActor::StaticClass(), TEXT("ActorHasTag"), FVector2D(1680, 500));
		Ctx.Connect(ActorElem, Ctx.Pin(HasSeqTag, UEdGraphSchema_K2::PN_Self));
		Ctx.SetDef(Ctx.Pin(HasSeqTag, TEXT("Tag")), TEXT("SequencerActor"));

		auto* AndMode1Tag = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(1920, 450));
		Ctx.Connect(Ctx.Pin(EqMode1, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndMode1Tag, TEXT("A")));
		Ctx.Connect(Ctx.Pin(HasSeqTag, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndMode1Tag, TEXT("B")));

		auto* OrVisGate = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 3, FVector2D(2140, 300));
		Ctx.Connect(Ctx.Pin(NotMode1, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrVisGate, TEXT("A")));
		Ctx.Connect(Ctx.Pin(NotHidden, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrVisGate, TEXT("B")));
		Ctx.Connect(Ctx.Pin(AndMode1Tag, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrVisGate, TEXT("C")));

		auto* BrVisGate = Ctx.MakeBranch(G, FVector2D(2340, 0));
		Ctx.Connect(Ctx.Pin(OrVisGate, UEdGraphSchema_K2::PN_ReturnValue), BrVisGate->GetConditionPin());
		Ctx.Connect(BrActValid->GetThenPin(), Ctx.Pin(BrVisGate, UEdGraphSchema_K2::PN_Execute));

		// Iterate USkinnedMeshComponent on Actor
		auto* GetComps = Ctx.MakeCall(G, AActor::StaticClass(), TEXT("K2_GetComponentsByClass"), FVector2D(2400, 140));
		Ctx.Connect(ActorElem, Ctx.Pin(GetComps, UEdGraphSchema_K2::PN_Self));
		Ctx.SetDefObj(Ctx.Pin(GetComps, TEXT("ComponentClass")), USkinnedMeshComponent::StaticClass());

		auto* CompLoop = Ctx.MakeForEach(G, FVector2D(2680, 0));
		Ctx.Connect(BrVisGate->GetThenPin(), Ctx.Pin(CompLoop, TEXT("Exec")));
		Ctx.Connect(Ctx.Pin(GetComps, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(CompLoop, TEXT("Array")));

		auto* CastSkinned = Ctx.MakeDynamicCast(G, USkinnedMeshComponent::StaticClass(), FVector2D(2960, 0));
		Ctx.Connect(Ctx.Pin(CompLoop, TEXT("LoopBody")), Ctx.Pin(CastSkinned, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(CompLoop, TEXT("Array Element")), CastSkinned->GetCastSourcePin());

		UEdGraphPin* MeshPin = CastSkinned->GetCastResultPin();
		auto* ResolveIdx = Ctx.MakeSelfCall(G, HubBP, TEXT("ResolveModIndexForMesh"), FVector2D(3260, 0));
		Ctx.Connect(CastSkinned->GetValidCastPin(), Ctx.Pin(ResolveIdx, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(MeshPin, Ctx.Pin(ResolveIdx, TEXT("TargetMesh")));

		auto* Ge0 = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("GreaterEqual_IntInt"), FVector2D(3520, 140));
		Ctx.Connect(Ctx.Pin(ResolveIdx, TEXT("OutModIndex")), Ctx.Pin(Ge0, TEXT("A")));
		Ctx.SetDef(Ctx.Pin(Ge0, TEXT("B")), TEXT("0"));

		auto* BrMatched = Ctx.MakeBranch(G, FVector2D(3720, 0));
		Ctx.Connect(Ctx.Pin(ResolveIdx, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BrMatched, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(Ge0, UEdGraphSchema_K2::PN_ReturnValue), BrMatched->GetConditionPin());

		// Then (OutModIndex >= 0): RegisterShowcaseMesh(Mesh) -> if (!Actor.bHidden && Mesh.IsVisible()) ApplyModStateToSingleMesh(Mesh, OutModIndex, false)
		auto* RegMatched = Ctx.MakeSelfCall(G, HubBP, TEXT("RegisterShowcaseMesh"), FVector2D(3980, -100));
		Ctx.Connect(BrMatched->GetThenPin(), Ctx.Pin(RegMatched, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(MeshPin, Ctx.Pin(RegMatched, TEXT("TargetMesh")));

		auto* MeshVis = Ctx.MakeCall(G, USceneComponent::StaticClass(), TEXT("IsVisible"), FVector2D(3980, 40));
		Ctx.Connect(MeshPin, Ctx.Pin(MeshVis, UEdGraphSchema_K2::PN_Self));
		auto* AndApplyVis = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(4220, 0));
		Ctx.Connect(Ctx.Pin(NotHidden, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndApplyVis, TEXT("A")));
		Ctx.Connect(Ctx.Pin(MeshVis, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndApplyVis, TEXT("B")));
		auto* BrApplyNow = Ctx.MakeBranch(G, FVector2D(4420, -100));
		Ctx.Connect(Ctx.Pin(RegMatched, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BrApplyNow, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(AndApplyVis, UEdGraphSchema_K2::PN_ReturnValue), BrApplyNow->GetConditionPin());

		auto* ApplyNow = Ctx.MakeSelfCall(G, HubBP, TEXT("ApplyModStateToSingleMesh"), FVector2D(4680, -100));
		Ctx.Connect(BrApplyNow->GetThenPin(), Ctx.Pin(ApplyNow, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(MeshPin, Ctx.Pin(ApplyNow, TEXT("TargetMesh")));
		Ctx.Connect(Ctx.Pin(ResolveIdx, TEXT("OutModIndex")), Ctx.Pin(ApplyNow, TEXT("ModIndex")));
		Ctx.SetDef(Ctx.Pin(ApplyNow, TEXT("bForce")), TEXT("false"));

		// Else (OutModIndex < 0): register if asset is null on Mode 0 or (Mode 1 && SequencerActor), OR PresentalRole actor for pooled swaps
		auto* GetAsset = Ctx.MakeCall(G, USkinnedMeshComponent::StaticClass(), TEXT("GetSkinnedAsset"), FVector2D(3980, 260));
		Ctx.Connect(MeshPin, Ctx.Pin(GetAsset, UEdGraphSchema_K2::PN_Self));
		auto* IsValidAsset = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(4220, 260));
		Ctx.Connect(Ctx.Pin(GetAsset, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(IsValidAsset, TEXT("Object")));
		auto* NotAsset = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Not_PreBool"), FVector2D(4420, 260));
		Ctx.Connect(Ctx.Pin(IsValidAsset, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(NotAsset, TEXT("A")));

		auto* GetActCls = Ctx.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetObjectClass"), FVector2D(3980, 420));
		Ctx.Connect(ActorElem, Ctx.Pin(GetActCls, TEXT("Object")));
		auto* GetPresCls = Ctx.MakeSelfVarGet(G, HubBP, TEXT("CachedPresentalRoleClass"), FVector2D(3980, 500));
		auto* ValidPres = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValidClass"), FVector2D(4200, 500));
		auto* IsPres = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("ClassIsChildOf"), FVector2D(4200, 420));
		Ctx.Connect(Ctx.Pin(GetPresCls, TEXT("CachedPresentalRoleClass"), EGPD_Output), Ctx.Pin(ValidPres, TEXT("Class")));
		Ctx.Connect(Ctx.Pin(GetActCls, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(IsPres, TEXT("TestClass")));
		Ctx.Connect(Ctx.Pin(GetPresCls, TEXT("CachedPresentalRoleClass"), EGPD_Output), Ctx.Pin(IsPres, TEXT("ParentClass")));
		auto* AndPres = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(4420, 440));
		Ctx.Connect(Ctx.Pin(ValidPres, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndPres, TEXT("A")));
		Ctx.Connect(Ctx.Pin(IsPres, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndPres, TEXT("B")));

		auto* Mode0NullOrPres = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 2, FVector2D(4600, 360));
		Ctx.Connect(Ctx.Pin(NotAsset, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(Mode0NullOrPres, TEXT("A")));
		Ctx.Connect(Ctx.Pin(AndPres, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(Mode0NullOrPres, TEXT("B")));

		auto* AndMode0Reg = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(4780, 340));
		Ctx.Connect(Ctx.Pin(EqMode0, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndMode0Reg, TEXT("A")));
		Ctx.Connect(Ctx.Pin(Mode0NullOrPres, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndMode0Reg, TEXT("B")));

		auto* AndMode1Reg = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(4780, 460));
		Ctx.Connect(Ctx.Pin(AndMode1Tag, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndMode1Reg, TEXT("A")));
		Ctx.Connect(Ctx.Pin(NotAsset, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndMode1Reg, TEXT("B")));

		auto* OrWatchUnmatched = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 2, FVector2D(4960, 380));
		Ctx.Connect(Ctx.Pin(AndMode0Reg, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrWatchUnmatched, TEXT("A")));
		Ctx.Connect(Ctx.Pin(AndMode1Reg, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrWatchUnmatched, TEXT("B")));

		auto* BrWatchUnmatched = Ctx.MakeBranch(G, FVector2D(4980, 180));
		Ctx.Connect(BrMatched->GetElsePin(), Ctx.Pin(BrWatchUnmatched, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(OrWatchUnmatched, UEdGraphSchema_K2::PN_ReturnValue), BrWatchUnmatched->GetConditionPin());

		auto* RegUnmatched = Ctx.MakeSelfCall(G, HubBP, TEXT("RegisterShowcaseMesh"), FVector2D(5240, 180));
		Ctx.Connect(BrWatchUnmatched->GetThenPin(), Ctx.Pin(RegUnmatched, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(MeshPin, Ctx.Pin(RegUnmatched, TEXT("TargetMesh")));

		return !Ctx.bFailed;
	}

	static bool PopulateEnforceVisibleTrackedMods(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("EnforceVisibleTrackedMods"));
		if (!G) return false;
		auto* Entry = FindEntry(Ctx, G);
		if (!Entry) return false;

		auto* GetTM = Ctx.MakeSelfVarGet(G, HubBP, TEXT("TrackedMeshes"), FVector2D(200, 140));
		auto* GetTI = Ctx.MakeSelfVarGet(G, HubBP, TEXT("TrackedMeshModIndices"), FVector2D(420, 240));
		auto* Loop = Ctx.MakeForEach(G, FVector2D(440, 0));

		Ctx.Connect(Ctx.Pin(Entry, UEdGraphSchema_K2::PN_Then), Ctx.Pin(Loop, TEXT("Exec")));
		Ctx.Connect(Ctx.Pin(GetTM, TEXT("TrackedMeshes"), EGPD_Output), Ctx.Pin(Loop, TEXT("Array")));

		UEdGraphPin* MeshElem = Ctx.Pin(Loop, TEXT("Array Element"));
		auto* IsValidM = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(760, 140));
		auto* BrValidM = Ctx.MakeBranch(G, FVector2D(960, 0));
		Ctx.Connect(MeshElem, Ctx.Pin(IsValidM, TEXT("Object")));
		Ctx.Connect(Ctx.Pin(IsValidM, UEdGraphSchema_K2::PN_ReturnValue), BrValidM->GetConditionPin());
		Ctx.Connect(Ctx.Pin(Loop, TEXT("LoopBody")), Ctx.Pin(BrValidM, UEdGraphSchema_K2::PN_Execute));

		auto* GetOwn = Ctx.MakeCall(G, UActorComponent::StaticClass(), TEXT("GetOwner"), FVector2D(1020, 180));
		auto* IsValidO = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(1240, 180));
		auto* BrValidO = Ctx.MakeBranch(G, FVector2D(1440, 0));
		Ctx.Connect(MeshElem, Ctx.Pin(GetOwn, UEdGraphSchema_K2::PN_Self));
		Ctx.Connect(Ctx.Pin(GetOwn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(IsValidO, TEXT("Object")));
		Ctx.Connect(Ctx.Pin(IsValidO, UEdGraphSchema_K2::PN_ReturnValue), BrValidO->GetConditionPin());
		Ctx.Connect(BrValidM->GetThenPin(), Ctx.Pin(BrValidO, UEdGraphSchema_K2::PN_Execute));

		auto* GetHidden = Ctx.MakeExternalVarGet(G, AActor::StaticClass(), TEXT("bHidden"), FVector2D(1460, 220));
		auto* NotHidden = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Not_PreBool"), FVector2D(1640, 220));
		auto* MeshVis = Ctx.MakeCall(G, USceneComponent::StaticClass(), TEXT("IsVisible"), FVector2D(1460, 320));
		auto* AndVis = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(1840, 240));
		auto* BrVis = Ctx.MakeBranch(G, FVector2D(2020, 0));

		Ctx.Connect(Ctx.Pin(GetOwn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(GetHidden, UEdGraphSchema_K2::PN_Self));
		Ctx.Connect(Ctx.Pin(GetHidden, TEXT("bHidden"), EGPD_Output), Ctx.Pin(NotHidden, TEXT("A")));
		Ctx.Connect(MeshElem, Ctx.Pin(MeshVis, UEdGraphSchema_K2::PN_Self));
		Ctx.Connect(Ctx.Pin(NotHidden, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndVis, TEXT("A")));
		Ctx.Connect(Ctx.Pin(MeshVis, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndVis, TEXT("B")));
		Ctx.Connect(Ctx.Pin(AndVis, UEdGraphSchema_K2::PN_ReturnValue), BrVis->GetConditionPin());
		Ctx.Connect(BrValidO->GetThenPin(), Ctx.Pin(BrVis, UEdGraphSchema_K2::PN_Execute));

		auto* ArrGet = Ctx.MakeArrayCall(G, TEXT("Array_Get"), FVector2D(2020, 180));
		Ctx.Connect(Ctx.Pin(GetTI, TEXT("TrackedMeshModIndices"), EGPD_Output), Ctx.Pin(ArrGet, TEXT("TargetArray")));
		Ctx.Connect(Ctx.Pin(Loop, TEXT("Array Index")), Ctx.Pin(ArrGet, TEXT("Index")));

		auto* ApplyS = Ctx.MakeSelfCall(G, HubBP, TEXT("ApplyModStateToSingleMesh"), FVector2D(2320, 0));
		Ctx.Connect(BrVis->GetThenPin(), Ctx.Pin(ApplyS, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(MeshElem, Ctx.Pin(ApplyS, TEXT("TargetMesh")));
		Ctx.Connect(Ctx.Pin(ArrGet, TEXT("Item")), Ctx.Pin(ApplyS, TEXT("ModIndex")));
		Ctx.SetDef(Ctx.Pin(ApplyS, TEXT("bForce")), TEXT("false"));

		return !Ctx.bFailed;
	}

	static bool PatchHubEventGraph(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("EventGraph"));
		if (!G) return false;

		auto* SetPlotCls = Ctx.GetVarNodeAt(G, 20, TEXT("CachedPlotActorClass"));
		auto* SetLastScanT = Ctx.GetVarNodeAt(G, 101, TEXT("LastShowcaseScanTime"));
		auto* SetPruneAccum = Ctx.GetVarNodeAt(G, 102, TEXT("PruneAccum"));
		auto* ResizeKeys = Ctx.GetNodeAt<UK2Node_CallArrayFunction>(G, 104, TEXT("Array_Resize"));
		auto* SetLastPlotT = Ctx.GetVarNodeAt(G, 100, TEXT("LastPlotSyncTime"));
		if (Ctx.bFailed) return false;

		// 1. Chain CachedSkeletalMeshActorClass & CachedCharBaseClass after Set CachedPlotActorClass [20]
		UEdGraphPin* PlotThen = Ctx.Pin(SetPlotCls, UEdGraphSchema_K2::PN_Then);
		PlotThen->BreakAllPinLinks();

		auto* ResSkelCls = Ctx.MakeSelfCall(G, HubBP, TEXT("ResolveActorClassByPath"), FVector2D(3660, 0));
		Ctx.SetDef(Ctx.Pin(ResSkelCls, TEXT("ClassPathString")), TEXT("/Script/Engine.SkeletalMeshActor"));
		auto* SetSkelCls = Ctx.MakeSelfVarSet(G, HubBP, TEXT("CachedSkeletalMeshActorClass"), FVector2D(3980, 0));
		Ctx.Connect(PlotThen, Ctx.Pin(ResSkelCls, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(ResSkelCls, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetSkelCls, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(ResSkelCls, TEXT("ActorClass")), Ctx.Pin(SetSkelCls, TEXT("CachedSkeletalMeshActorClass"), EGPD_Input));

		auto* ResCharCls = Ctx.MakeSelfCall(G, HubBP, TEXT("ResolveActorClassByPath"), FVector2D(4300, 0));
		Ctx.SetDef(Ctx.Pin(ResCharCls, TEXT("ClassPathString")), TEXT("/Script/SPGameFramework.SPGameCharacterBase"));
		auto* SetCharCls = Ctx.MakeSelfVarSet(G, HubBP, TEXT("CachedCharBaseClass"), FVector2D(4620, 0));
		Ctx.Connect(Ctx.Pin(SetSkelCls, UEdGraphSchema_K2::PN_Then), Ctx.Pin(ResCharCls, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(ResCharCls, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetCharCls, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(ResCharCls, TEXT("ActorClass")), Ctx.Pin(SetCharCls, TEXT("CachedCharBaseClass"), EGPD_Input));

		auto* ResInterPlotCls = Ctx.MakeSelfCall(G, HubBP, TEXT("ResolveActorClassByPath"), FVector2D(4940, 0));
		Ctx.SetDef(Ctx.Pin(ResInterPlotCls, TEXT("ClassPathString")), TEXT("/Script/SPGameFramework.InteractingPlotActor"));
		auto* SetInterPlotCls = Ctx.MakeSelfVarSet(G, HubBP, TEXT("CachedInteractingPlotClass"), FVector2D(5260, 0));
		Ctx.Connect(Ctx.Pin(SetCharCls, UEdGraphSchema_K2::PN_Then), Ctx.Pin(ResInterPlotCls, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(ResInterPlotCls, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetInterPlotCls, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(ResInterPlotCls, TEXT("ActorClass")), Ctx.Pin(SetInterPlotCls, TEXT("CachedInteractingPlotClass"), EGPD_Input));
		Ctx.Connect(Ctx.Pin(SetInterPlotCls, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetLastPlotT, UEdGraphSchema_K2::PN_Execute));

		// 2. Initialize V3/V4 state tracking timers and edge flags after PruneAccum [102]
		(void)SetLastScanT;
		UEdGraphPin* PruneThen = Ctx.Pin(SetPruneAccum, UEdGraphSchema_K2::PN_Then);
		PruneThen->BreakAllPinLinks();

		auto* SetPawnT = Ctx.MakeSelfVarSet(G, HubBP, TEXT("LastPawnScanTime"), FVector2D(3980, -360));
		Ctx.SetDef(Ctx.Pin(SetPawnT, TEXT("LastPawnScanTime"), EGPD_Input), TEXT("-10.0"));
		auto* SetEnfT = Ctx.MakeSelfVarSet(G, HubBP, TEXT("LastShowcaseEnforceTime"), FVector2D(4220, -360));
		Ctx.SetDef(Ctx.Pin(SetEnfT, TEXT("LastShowcaseEnforceTime"), EGPD_Input), TEXT("-10.0"));
		auto* SetPawnBudget = Ctx.MakeSelfVarSet(G, HubBP, TEXT("PawnScanBudget"), FVector2D(4480, -360));
		Ctx.SetDef(Ctx.Pin(SetPawnBudget, TEXT("PawnScanBudget"), EGPD_Input), TEXT("6"));
		auto* SetLastPHid = Ctx.MakeSelfVarSet(G, HubBP, TEXT("bLastPawnHidden"), FVector2D(4720, -360));
		Ctx.SetDef(Ctx.Pin(SetLastPHid, TEXT("bLastPawnHidden"), EGPD_Input), TEXT("false"));
		auto* SetStoryVis = Ctx.MakeSelfVarSet(G, HubBP, TEXT("bStoryWatchVis"), FVector2D(4960, -360));
		Ctx.SetDef(Ctx.Pin(SetStoryVis, TEXT("bStoryWatchVis"), EGPD_Input), TEXT("false"));
		auto* SetStoryT = Ctx.MakeSelfVarSet(G, HubBP, TEXT("LastStoryRescanTime"), FVector2D(5200, -360));
		Ctx.SetDef(Ctx.Pin(SetStoryT, TEXT("LastStoryRescanTime"), EGPD_Input), TEXT("-10.0"));

		Ctx.Connect(PruneThen, Ctx.Pin(SetPawnT, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(SetPawnT, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetEnfT, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(SetEnfT, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetPawnBudget, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(SetPawnBudget, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetLastPHid, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(SetLastPHid, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetStoryVis, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(SetStoryVis, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetStoryT, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(SetStoryT, UEdGraphSchema_K2::PN_Then), Ctx.Pin(ResizeKeys, UEdGraphSchema_K2::PN_Execute));

		return !Ctx.bFailed;
	}

	static bool PatchRegisterModFromConfig(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("RegisterModFromConfig"));
		if (!G) return false;

		auto* Entry = Ctx.GetNodeAt<UK2Node_FunctionEntry>(G, 0, TEXT("Entry"));
		auto* RetNode = Ctx.GetNodeAt<UK2Node_FunctionResult>(G, 1, TEXT("Result"));
		auto* SetRetElse = Ctx.GetVarNodeAt(G, 12, TEXT("RetModIdx"));
		auto* Seq = Ctx.GetNodeAt<UK2Node_ExecutionSequence>(G, 106, TEXT("EndSeq"));
		auto* GetRetIdx = Ctx.GetVarNodeAt(G, 131, TEXT("RetModIdx"));
		if (Ctx.bFailed) return false;

		UEdGraphPin* RetExec = Ctx.Pin(RetNode, UEdGraphSchema_K2::PN_Execute);
		RetExec->BreakAllPinLinks();

		// Wire first-registration tail [106].then_3 -> ApplyModStateToSingleMesh(TargetMesh, RetModIdx, true) -> helper tail
		auto* ApplyFirst = Ctx.MakeSelfCall(G, HubBP, TEXT("ApplyModStateToSingleMesh"), FVector2D(4720, 1980));
		Ctx.Connect(Seq->GetThenPinGivenIndex(3), Ctx.Pin(ApplyFirst, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(Entry, TEXT("TargetMesh")), Ctx.Pin(ApplyFirst, TEXT("TargetMesh")));
		Ctx.Connect(Ctx.Pin(GetRetIdx, TEXT("RetModIdx"), EGPD_Output), Ctx.Pin(ApplyFirst, TEXT("ModIndex")));
		Ctx.SetDef(Ctx.Pin(ApplyFirst, TEXT("bForce")), TEXT("true"));

		// Shared tail: if TargetMesh's owner is valid && != CurPawn, RegisterShowcaseMesh(TargetMesh) -> ReturnNode
		auto* IsValidMesh = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(4720, 1600));
		auto* GetOwn = Ctx.MakeCall(G, UActorComponent::StaticClass(), TEXT("GetOwner"), FVector2D(4720, 1500));
		auto* GetPawn = Ctx.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetPlayerPawn"), FVector2D(4720, 1400));
		auto* IsValidOwn = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(4940, 1500));
		auto* NeqPawn = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("NotEqual_ObjectObject"), FVector2D(4940, 1400));
		auto* AndWatch = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 3, FVector2D(5160, 1520));
		auto* BrWatch = Ctx.MakeBranch(G, FVector2D(5360, 1600));
		auto* RegSc = Ctx.MakeSelfCall(G, HubBP, TEXT("RegisterShowcaseMesh"), FVector2D(5620, 1540));

		Ctx.Connect(Ctx.Pin(Entry, TEXT("TargetMesh")), Ctx.Pin(IsValidMesh, TEXT("Object")));
		Ctx.Connect(Ctx.Pin(Entry, TEXT("TargetMesh")), Ctx.Pin(GetOwn, UEdGraphSchema_K2::PN_Self));
		Ctx.Connect(Ctx.Pin(GetOwn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(IsValidOwn, TEXT("Object")));
		Ctx.Connect(Ctx.Pin(GetOwn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(NeqPawn, TEXT("A")));
		Ctx.Connect(Ctx.Pin(GetPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(NeqPawn, TEXT("B")));
		Ctx.Connect(Ctx.Pin(IsValidMesh, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndWatch, TEXT("A")));
		Ctx.Connect(Ctx.Pin(IsValidOwn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndWatch, TEXT("B")));
		Ctx.Connect(Ctx.Pin(NeqPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndWatch, TEXT("C")));
		Ctx.Connect(Ctx.Pin(AndWatch, UEdGraphSchema_K2::PN_ReturnValue), BrWatch->GetConditionPin());

		Ctx.Connect(Ctx.Pin(ApplyFirst, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BrWatch, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(SetRetElse, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BrWatch, UEdGraphSchema_K2::PN_Execute));

		Ctx.Connect(BrWatch->GetThenPin(), Ctx.Pin(RegSc, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(Entry, TEXT("TargetMesh")), Ctx.Pin(RegSc, TEXT("TargetMesh")));
		Ctx.Connect(Ctx.Pin(RegSc, UEdGraphSchema_K2::PN_Then), RetExec);
		Ctx.Connect(BrWatch->GetElsePin(), RetExec);

		return !Ctx.bFailed;
	}

	static bool PatchProcessSingleActorForMods(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("ProcessSingleActorForMods"));
		if (!G) return false;

		auto* Entry = Ctx.GetNodeAt<UK2Node_FunctionEntry>(G, 0, TEXT("Entry"));
		auto* IsValidTarget = Ctx.GetCallNodeAt(G, 1, TEXT("IsValid"));
		auto* NotHidden = Ctx.GetCallNodeAt(G, 3, TEXT("Not_PreBool"));
		auto* BrActorOk = Ctx.GetNodeAt<UK2Node_IfThenElse>(G, 5, TEXT("BrActorOk"));
		auto* CompLoop = Ctx.GetNodeAt<UK2Node_MacroInstance>(G, 7, TEXT("CompLoop"));
		auto* CastSkinned = Ctx.GetNodeAt<UK2Node_DynamicCast>(G, 8, TEXT("CastSkinned"));
		auto* ResolveIdx = Ctx.GetCallNodeAt(G, 9, TEXT("ResolveModIndexForMesh"));
		auto* BrMatched = Ctx.GetNodeAt<UK2Node_IfThenElse>(G, 11, TEXT("BrMatched"));
		auto* CastSkeletal = Ctx.GetNodeAt<UK2Node_DynamicCast>(G, 12, TEXT("CastSkeletal"));
		auto* GetDisablePABP = Ctx.GetCallNodeAt(G, 13, TEXT("GetDisablePostProcessBlueprint"));
		auto* RegSc = Ctx.GetCallNodeAt(G, 15, TEXT("RegisterShowcaseMesh"));
		if (Ctx.bFailed) return false;

		UEdGraphPin* TargetActorPin = Ctx.Pin(Entry, TEXT("TargetActor"));
		UEdGraphPin* SkinnedMeshPin = CastSkinned->GetCastResultPin();

		// 1. Allow hidden actor if TargetActor == CurPawn, IsShowcaseActor(TargetActor, false), or Plot/CharBase/InteractingPlotActor
		UEdGraphPin* EntryThen = Ctx.Pin(Entry, UEdGraphSchema_K2::PN_Then);
		EntryThen->BreakAllPinLinks();
		BrActorOk->GetConditionPin()->BreakAllPinLinks();

		auto* BrValidActor = Ctx.MakeBranch(G, FVector2D(220, 0));
		Ctx.Connect(EntryThen, Ctx.Pin(BrValidActor, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(IsValidTarget, UEdGraphSchema_K2::PN_ReturnValue), BrValidActor->GetConditionPin());

		auto* IsScCall = Ctx.MakeSelfCall(G, HubBP, TEXT("IsShowcaseActor"), FVector2D(220, 340));
		Ctx.Connect(BrValidActor->GetThenPin(), Ctx.Pin(IsScCall, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(TargetActorPin, Ctx.Pin(IsScCall, TEXT("TargetActor")));
		Ctx.SetDef(Ctx.Pin(IsScCall, TEXT("bIncludeUntaggedSkeletal")), TEXT("false"));

		auto* GetPawn = Ctx.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetPlayerPawn"), FVector2D(220, 480));
		auto* EqPawn = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("EqualEqual_ObjectObject"), FVector2D(460, 480));
		Ctx.Connect(TargetActorPin, Ctx.Pin(EqPawn, TEXT("A")));
		Ctx.Connect(Ctx.Pin(GetPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(EqPawn, TEXT("B")));

		auto* GetActorCls = Ctx.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetObjectClass"), FVector2D(220, 620));
		Ctx.Connect(TargetActorPin, Ctx.Pin(GetActorCls, TEXT("Object")));
		auto MakeClsCheck = [&](FName ClsVarName, float Y) -> UEdGraphPin*
		{
			auto* VCls = Ctx.MakeSelfVarGet(G, HubBP, ClsVarName, FVector2D(420, Y));
			auto* ValCls = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValidClass"), FVector2D(660, Y));
			auto* ChildOf = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("ClassIsChildOf"), FVector2D(660, Y + 80));
			Ctx.Connect(Ctx.Pin(VCls, ClsVarName, EGPD_Output), Ctx.Pin(ValCls, TEXT("Class")));
			Ctx.Connect(Ctx.Pin(GetActorCls, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(ChildOf, TEXT("TestClass")));
			Ctx.Connect(Ctx.Pin(VCls, ClsVarName, EGPD_Output), Ctx.Pin(ChildOf, TEXT("ParentClass")));
			auto* AndCls = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(900, Y + 30));
			Ctx.Connect(Ctx.Pin(ValCls, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndCls, TEXT("A")));
			Ctx.Connect(Ctx.Pin(ChildOf, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndCls, TEXT("B")));
			return Ctx.Pin(AndCls, UEdGraphSchema_K2::PN_ReturnValue);
		};
		auto* OrPlotNPC = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 3, FVector2D(1120, 660));
		Ctx.Connect(MakeClsCheck(TEXT("CachedPlotActorClass"), 600.f), Ctx.Pin(OrPlotNPC, TEXT("A")));
		Ctx.Connect(MakeClsCheck(TEXT("CachedCharBaseClass"), 780.f), Ctx.Pin(OrPlotNPC, TEXT("B")));
		Ctx.Connect(MakeClsCheck(TEXT("CachedInteractingPlotClass"), 960.f), Ctx.Pin(OrPlotNPC, TEXT("C")));

		auto* OrScanAllowed = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 4, FVector2D(500, 260));
		Ctx.Connect(Ctx.Pin(NotHidden, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrScanAllowed, TEXT("A")));
		Ctx.Connect(Ctx.Pin(EqPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrScanAllowed, TEXT("B")));
		Ctx.Connect(Ctx.Pin(IsScCall, TEXT("bIsShowcase")), Ctx.Pin(OrScanAllowed, TEXT("C")));
		Ctx.Connect(Ctx.Pin(OrPlotNPC, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrScanAllowed, TEXT("D")));

		Ctx.Connect(Ctx.Pin(IsScCall, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BrActorOk, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(OrScanAllowed, UEdGraphSchema_K2::PN_ReturnValue), BrActorOk->GetConditionPin());

		(void)CompLoop;

		// 2. When OutModIndex >= 0: apply state immediately if visible, AND register showcase if non-CurPawn OR DisablePABP
		BrMatched->GetThenPin()->BreakAllPinLinks();
		BrMatched->GetElsePin()->BreakAllPinLinks();
		Ctx.Pin(CastSkeletal, UEdGraphSchema_K2::PN_Execute)->BreakAllPinLinks();
		Ctx.Pin(RegSc, UEdGraphSchema_K2::PN_Execute)->BreakAllPinLinks();

		auto* MeshVis = Ctx.MakeCall(G, USceneComponent::StaticClass(), TEXT("IsVisible"), FVector2D(2100, -180));
		Ctx.Connect(SkinnedMeshPin, Ctx.Pin(MeshVis, UEdGraphSchema_K2::PN_Self));
		auto* AndVisNow = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(2280, -180));
		Ctx.Connect(Ctx.Pin(NotHidden, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndVisNow, TEXT("A")));
		Ctx.Connect(Ctx.Pin(MeshVis, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndVisNow, TEXT("B")));

		auto* BrVisNow = Ctx.MakeBranch(G, FVector2D(2280, -20));
		Ctx.Connect(BrMatched->GetThenPin(), Ctx.Pin(BrVisNow, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(AndVisNow, UEdGraphSchema_K2::PN_ReturnValue), BrVisNow->GetConditionPin());

		auto* ApplyNow = Ctx.MakeSelfCall(G, HubBP, TEXT("ApplyModStateToSingleMesh"), FVector2D(2520, -160));
		Ctx.Connect(BrVisNow->GetThenPin(), Ctx.Pin(ApplyNow, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(SkinnedMeshPin, Ctx.Pin(ApplyNow, TEXT("TargetMesh")));
		Ctx.Connect(Ctx.Pin(ResolveIdx, TEXT("OutModIndex")), Ctx.Pin(ApplyNow, TEXT("ModIndex")));
		Ctx.SetDef(Ctx.Pin(ApplyNow, TEXT("bForce")), TEXT("false"));

		auto* NeqPawn = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Not_PreBool"), FVector2D(2520, 40));
		Ctx.Connect(Ctx.Pin(EqPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(NeqPawn, TEXT("A")));

		auto* BrNotPawn = Ctx.MakeBranch(G, FVector2D(2760, 0));
		Ctx.Connect(Ctx.Pin(ApplyNow, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BrNotPawn, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(BrVisNow->GetElsePin(), Ctx.Pin(BrNotPawn, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(NeqPawn, UEdGraphSchema_K2::PN_ReturnValue), BrNotPawn->GetConditionPin());

		Ctx.Connect(BrNotPawn->GetThenPin(), Ctx.Pin(RegSc, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(BrNotPawn->GetElsePin(), Ctx.Pin(CastSkeletal, UEdGraphSchema_K2::PN_Execute));

		// Keep [14] checking GetDisablePostProcessBlueprint -> RegisterShowcaseMesh
		auto* BrDisablePABP = Ctx.GetNodeAt<UK2Node_IfThenElse>(G, 14, TEXT("BrDisablePABP"));
		if (!BrDisablePABP) return false;
		(void)GetDisablePABP;
		Ctx.Connect(BrDisablePABP->GetThenPin(), Ctx.Pin(RegSc, UEdGraphSchema_K2::PN_Execute));

		// 3. On OutModIndex < 0: if SkinnedAsset == null && (TargetActor == CurPawn || IsShowcaseActor), register in ShowcaseMeshes so null->mesh async load triggers immediately!
		auto* GetAsset = Ctx.MakeCall(G, USkinnedMeshComponent::StaticClass(), TEXT("GetSkinnedAsset"), FVector2D(2100, 320));
		Ctx.Connect(SkinnedMeshPin, Ctx.Pin(GetAsset, UEdGraphSchema_K2::PN_Self));
		auto* IsValidAsset = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(2320, 320));
		Ctx.Connect(Ctx.Pin(GetAsset, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(IsValidAsset, TEXT("Object")));
		auto* NotAsset = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Not_PreBool"), FVector2D(2520, 320));
		Ctx.Connect(Ctx.Pin(IsValidAsset, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(NotAsset, TEXT("A")));

		auto* OrPawnOrSc = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 3, FVector2D(2520, 420));
		Ctx.Connect(Ctx.Pin(EqPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrPawnOrSc, TEXT("A")));
		Ctx.Connect(Ctx.Pin(IsScCall, TEXT("bIsShowcase")), Ctx.Pin(OrPawnOrSc, TEXT("B")));
		Ctx.Connect(Ctx.Pin(OrPlotNPC, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrPawnOrSc, TEXT("C")));

		auto* AndRegNull = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(2740, 360));
		Ctx.Connect(Ctx.Pin(NotAsset, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndRegNull, TEXT("A")));
		Ctx.Connect(Ctx.Pin(OrPawnOrSc, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndRegNull, TEXT("B")));

		auto* BrRegNull = Ctx.MakeBranch(G, FVector2D(2920, 260));
		Ctx.Connect(BrMatched->GetElsePin(), Ctx.Pin(BrRegNull, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(AndRegNull, UEdGraphSchema_K2::PN_ReturnValue), BrRegNull->GetConditionPin());
		Ctx.Connect(BrRegNull->GetThenPin(), Ctx.Pin(RegSc, UEdGraphSchema_K2::PN_Execute));

		return !Ctx.bFailed;
	}

	static bool PatchRefreshShowcaseActors(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("RefreshShowcaseActors"));
		if (!G) return false;

		auto* SetScanTime = Ctx.GetVarNodeAt(G, 3, TEXT("LastShowcaseScanTime"));
		if (Ctx.bFailed) return false;

		UEdGraphPin* ScanThen = Ctx.Pin(SetScanTime, UEdGraphSchema_K2::PN_Then);
		ScanThen->BreakAllPinLinks();

		// Remove old duplicated nodes [4..28]
		TArray<UEdGraphNode*> ToRemove;
		for (int32 i = 4; i < G->Nodes.Num(); ++i)
		{
			ToRemove.Add(G->Nodes[i]);
		}
		for (UEdGraphNode* Old : ToRemove)
		{
			Old->BreakAllNodeLinks();
			G->RemoveNode(Old);
		}

		auto* Seq = Ctx.MakeSequence(G, 6, FVector2D(680, 0));
		Ctx.Connect(ScanThen, Ctx.Pin(Seq, UEdGraphSchema_K2::PN_Execute));

		auto AddScanCall = [&](int32 SeqIdx, FName VarName, int32 Mode, float Y)
		{
			auto* VG = Ctx.MakeSelfVarGet(G, HubBP, VarName, FVector2D(940, Y + 120));
			auto* Call = Ctx.MakeSelfCall(G, HubBP, TEXT("ScanShowcaseActorClass"), FVector2D(1200, Y));
			Ctx.Connect(Seq->GetThenPinGivenIndex(SeqIdx), Ctx.Pin(Call, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(VG, VarName, EGPD_Output), Ctx.Pin(Call, TEXT("ActorClass")));
			Ctx.SetDef(Ctx.Pin(Call, TEXT("ScanMode")), FString::FromInt(Mode));
		};

		AddScanCall(0, TEXT("CachedPresentalRoleClass"), 0, -240.f);
		AddScanCall(1, TEXT("CachedSeqCharClass"), 0, -60.f);
		AddScanCall(2, TEXT("CachedSkeletalMeshActorClass"), 1, 120.f);
		AddScanCall(3, TEXT("CachedCharBaseClass"), 2, 300.f);
		AddScanCall(4, TEXT("CachedPlotActorClass"), 2, 480.f);
		AddScanCall(5, TEXT("CachedInteractingPlotClass"), 2, 660.f);

		return !Ctx.bFailed;
	}

	static bool PatchSyncForHotkey(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("SyncForHotkey"));
		if (!G) return false;

		auto* Entry = Ctx.GetNodeAt<UK2Node_FunctionEntry>(G, 0, TEXT("Entry"));
		auto* RefreshCall = Ctx.GetCallNodeAt(G, 1, TEXT("RefreshShowcaseActors"));
		auto* ProcessPawn = Ctx.GetCallNodeAt(G, 5, TEXT("ProcessSingleActorForMods"));
		auto* BrWatch = Ctx.GetNodeAt<UK2Node_IfThenElse>(G, 22, TEXT("BrWatch"));
		if (Ctx.bFailed) return false;

		// Bypass both cursor/empty gates and !bShowMouseCursor skip:
		// Entry -> RefreshShowcaseActors -> ProcessSingleActorForMods(CurPawn) -> [22] if (ShowcaseMeshes.Length > 0) WatchShowcaseMeshes
		UEdGraphPin* EntryThen = Ctx.Pin(Entry, UEdGraphSchema_K2::PN_Then);
		UEdGraphPin* RefreshExec = Ctx.Pin(RefreshCall, UEdGraphSchema_K2::PN_Execute);
		UEdGraphPin* RefreshThen = Ctx.Pin(RefreshCall, UEdGraphSchema_K2::PN_Then);
		UEdGraphPin* ProcExec = Ctx.Pin(ProcessPawn, UEdGraphSchema_K2::PN_Execute);
		UEdGraphPin* ProcThen = Ctx.Pin(ProcessPawn, UEdGraphSchema_K2::PN_Then);
		UEdGraphPin* WatchExec = Ctx.Pin(BrWatch, UEdGraphSchema_K2::PN_Execute);

		EntryThen->BreakAllPinLinks();
		RefreshExec->BreakAllPinLinks();
		RefreshThen->BreakAllPinLinks();
		ProcExec->BreakAllPinLinks();
		ProcThen->BreakAllPinLinks();
		WatchExec->BreakAllPinLinks();

		Ctx.Connect(EntryThen, RefreshExec);
		Ctx.Connect(RefreshThen, ProcExec);
		Ctx.Connect(ProcThen, WatchExec);

		return !Ctx.bFailed;
	}

	static bool PatchPruneTrackedMeshes(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("PruneTrackedMeshes"));
		if (!G) return false;

		auto* ArrGetMesh = Ctx.GetNodeAt<UK2Node_CallArrayFunction>(G, 11, TEXT("Array_Get"));
		auto* BrValid = Ctx.GetNodeAt<UK2Node_IfThenElse>(G, 14, TEXT("BrValidMesh"));
		auto* DoesMatch = Ctx.GetCallNodeAt(G, 15, TEXT("DoesMeshMatchMod"));
		if (Ctx.bFailed) return false;

		// Do not ShowAllSlotsAllLODs + prune merely because GetSkinnedAsset(Mesh) is temporarily null during async swap/assembly.
		BrValid->GetThenPin()->BreakAllPinLinks();

		auto* GetAsset = Ctx.MakeCall(G, USkinnedMeshComponent::StaticClass(), TEXT("GetSkinnedAsset"), FVector2D(1960, 140));
		Ctx.Connect(Ctx.Pin(ArrGetMesh, TEXT("Item")), Ctx.Pin(GetAsset, UEdGraphSchema_K2::PN_Self));
		auto* IsAssetValid = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(2140, 140));
		Ctx.Connect(Ctx.Pin(GetAsset, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(IsAssetValid, TEXT("Object")));

		auto* BrAssetValid = Ctx.MakeBranch(G, FVector2D(2020, 0));
		Ctx.Connect(BrValid->GetThenPin(), Ctx.Pin(BrAssetValid, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(IsAssetValid, UEdGraphSchema_K2::PN_ReturnValue), BrAssetValid->GetConditionPin());
		Ctx.Connect(BrAssetValid->GetThenPin(), Ctx.Pin(DoesMatch, UEdGraphSchema_K2::PN_Execute));

		return !Ctx.bFailed;
	}

	static bool PatchProcessSceneEvents(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("ProcessSceneEvents"));
		if (!G) return false;

		auto* Seq = Ctx.GetNodeAt<UK2Node_ExecutionSequence>(G, 1, TEXT("SceneSeq"));
		auto* SetLastPawn = Ctx.GetVarNodeAt(G, 8, TEXT("LastPlayerPawn"));
		auto* SelectVtBudget = Ctx.GetCallNodeAt(G, 17, TEXT("SelectInt"));
		auto* SetCursorBudget = Ctx.GetVarNodeAt(G, 25, TEXT("ShowcaseProbeBudget"));
		auto* SetLmbBudget = Ctx.GetVarNodeAt(G, 35, TEXT("ShowcaseProbeBudget"));
		auto* GeProbeBudget = Ctx.GetCallNodeAt(G, 37, TEXT("Greater_IntInt"));
		auto* BrProbe = Ctx.GetNodeAt<UK2Node_IfThenElse>(G, 39, TEXT("BrProbe"));
		auto* ProbeInterval = Ctx.GetCallNodeAt(G, 46, TEXT("GreaterEqual_DoubleDouble"));
		auto* BrHasShowcase = Ctx.GetNodeAt<UK2Node_IfThenElse>(G, 52, TEXT("BrHasShowcase"));
		auto* WatchCall = Ctx.GetCallNodeAt(G, 53, TEXT("WatchShowcaseMeshes"));
		auto* BrNeedsRefresh = Ctx.GetNodeAt<UK2Node_IfThenElse>(G, 54, TEXT("BrNeedsRefresh"));
		auto* SetRefreshBudget = Ctx.GetVarNodeAt(G, 57, TEXT("ShowcaseProbeBudget"));
		auto* GetTmpPawn = Ctx.GetVarNodeAt(G, 61, TEXT("TmpCurPawn"));
		auto* GetTmpVT = Ctx.GetVarNodeAt(G, 62, TEXT("TmpCurVT"));
		auto* PruneCall = Ctx.GetCallNodeAt(G, 64, TEXT("PruneTrackedMeshes"));
		auto* BrValidVTNeqPawn = Ctx.GetNodeAt<UK2Node_IfThenElse>(G, 83, TEXT("BrValidVTNeqPawn"));
		auto* CursorCooldown = Ctx.GetCallNodeAt(G, 104, TEXT("GreaterEqual_DoubleDouble"));
		auto* LmbCooldown = Ctx.GetCallNodeAt(G, 116, TEXT("GreaterEqual_DoubleDouble"));
		if (Ctx.bFailed) return false;

		// 1. On Pawn change: set PawnScanBudget = 6 & LastPawnScanTime = -10.0 before PruneTrackedMeshes
		UEdGraphPin* LastPawnThen = Ctx.Pin(SetLastPawn, UEdGraphSchema_K2::PN_Then);
		LastPawnThen->BreakAllPinLinks();
		auto* SetPB6 = Ctx.MakeSelfVarSet(G, HubBP, TEXT("PawnScanBudget"), FVector2D(1200, -680));
		Ctx.SetDef(Ctx.Pin(SetPB6, TEXT("PawnScanBudget"), EGPD_Input), TEXT("6"));
		auto* SetPTReset = Ctx.MakeSelfVarSet(G, HubBP, TEXT("LastPawnScanTime"), FVector2D(1380, -680));
		Ctx.SetDef(Ctx.Pin(SetPTReset, TEXT("LastPawnScanTime"), EGPD_Input), TEXT("-10.0"));
		Ctx.Connect(LastPawnThen, Ctx.Pin(SetPB6, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(SetPB6, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetPTReset, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(SetPTReset, UEdGraphSchema_K2::PN_Then), Ctx.Pin(PruneCall, UEdGraphSchema_K2::PN_Execute));

		// 1b. When ViewTarget returns to TmpCurPawn ([83].else): immediately re-sync CurPawn back from UI/Story!
		{
			auto* IsValidPVt = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(1520, -400));
			Ctx.Connect(Ctx.Pin(GetTmpPawn, TEXT("TmpCurPawn"), EGPD_Output), Ctx.Pin(IsValidPVt, TEXT("Object")));
			auto* EqVTPawn = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("EqualEqual_ObjectObject"), FVector2D(1720, -400));
			Ctx.Connect(Ctx.Pin(GetTmpVT, TEXT("TmpCurVT"), EGPD_Output), Ctx.Pin(EqVTPawn, TEXT("A")));
			Ctx.Connect(Ctx.Pin(GetTmpPawn, TEXT("TmpCurPawn"), EGPD_Output), Ctx.Pin(EqVTPawn, TEXT("B")));
			auto* AndBackToPawn = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(1920, -400));
			Ctx.Connect(Ctx.Pin(IsValidPVt, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndBackToPawn, TEXT("A")));
			Ctx.Connect(Ctx.Pin(EqVTPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndBackToPawn, TEXT("B")));

			auto* BrBackToPawn = Ctx.MakeBranch(G, FVector2D(2120, -360));
			Ctx.Connect(BrValidVTNeqPawn->GetElsePin(), Ctx.Pin(BrBackToPawn, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(AndBackToPawn, UEdGraphSchema_K2::PN_ReturnValue), BrBackToPawn->GetConditionPin());

			auto* SyncPawnBack = Ctx.MakeSelfCall(G, HubBP, TEXT("ProcessSingleActorForMods"), FVector2D(2360, -360));
			Ctx.Connect(BrBackToPawn->GetThenPin(), Ctx.Pin(SyncPawnBack, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(GetTmpPawn, TEXT("TmpCurPawn"), EGPD_Output), Ctx.Pin(SyncPawnBack, TEXT("TargetActor")));

			auto* ForceBack = Ctx.MakeSelfCall(G, HubBP, TEXT("ForceApplyAllModStates"), FVector2D(2660, -360));
			Ctx.Connect(Ctx.Pin(SyncPawnBack, UEdGraphSchema_K2::PN_Then), Ctx.Pin(ForceBack, UEdGraphSchema_K2::PN_Execute));

			auto* SetVtPB = Ctx.MakeSelfVarSet(G, HubBP, TEXT("PawnScanBudget"), FVector2D(2920, -360));
			Ctx.SetDef(Ctx.Pin(SetVtPB, TEXT("PawnScanBudget"), EGPD_Input), TEXT("4"));
			auto* SetVtPT = Ctx.MakeSelfVarSet(G, HubBP, TEXT("LastPawnScanTime"), FVector2D(3160, -360));
			Ctx.SetDef(Ctx.Pin(SetVtPT, TEXT("LastPawnScanTime"), EGPD_Input), TEXT("-10.0"));
			Ctx.Connect(Ctx.Pin(ForceBack, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetVtPB, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(SetVtPB, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetVtPT, UEdGraphSchema_K2::PN_Execute));
		}

		// 2. Extend budgets & shorten initial trigger cooldowns
		Ctx.SetDef(Ctx.Pin(SelectVtBudget, TEXT("A")), TEXT("6"));
		Ctx.SetDef(Ctx.Pin(SelectVtBudget, TEXT("B")), TEXT("3"));
		Ctx.SetDef(Ctx.Pin(SetCursorBudget, TEXT("ShowcaseProbeBudget"), EGPD_Input), TEXT("6"));
		Ctx.SetDef(Ctx.Pin(SetLmbBudget, TEXT("ShowcaseProbeBudget"), EGPD_Input), TEXT("5"));
		Ctx.SetDef(Ctx.Pin(SetRefreshBudget, TEXT("ShowcaseProbeBudget"), EGPD_Input), TEXT("3"));
		Ctx.SetDef(Ctx.Pin(CursorCooldown, TEXT("B")), TEXT("0.15"));
		Ctx.SetDef(Ctx.Pin(LmbCooldown, TEXT("B")), TEXT("0.15"));

		// 3. Remove TmpCurShow requirement on ShowcaseProbeBudget > 0 and change interval 0.20 -> 0.30
		BrProbe->GetConditionPin()->BreakAllPinLinks();
		Ctx.Connect(Ctx.Pin(GeProbeBudget, UEdGraphSchema_K2::PN_ReturnValue), BrProbe->GetConditionPin());
		Ctx.SetDef(Ctx.Pin(ProbeInterval, TEXT("B")), TEXT("0.30"));

		// 3b. Capture bStoryWatchVis from WatchShowcaseMeshes (and reset to false if ShowcaseMeshes is empty)
		{
			UEdGraphPin* WatchThen = Ctx.Pin(WatchCall, UEdGraphSchema_K2::PN_Then);
			WatchThen->BreakAllPinLinks();
			auto* SetWatchVisTrue = Ctx.MakeSelfVarSet(G, HubBP, TEXT("bStoryWatchVis"), FVector2D(1560, 620));
			Ctx.Connect(WatchThen, Ctx.Pin(SetWatchVisTrue, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(WatchCall, TEXT("bAnyVisibleShowcase")), Ctx.Pin(SetWatchVisTrue, TEXT("bStoryWatchVis"), EGPD_Input));
			Ctx.Connect(Ctx.Pin(SetWatchVisTrue, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BrNeedsRefresh, UEdGraphSchema_K2::PN_Execute));

			auto* SetWatchVisFalse = Ctx.MakeSelfVarSet(G, HubBP, TEXT("bStoryWatchVis"), FVector2D(1360, 880));
			Ctx.SetDef(Ctx.Pin(SetWatchVisFalse, TEXT("bStoryWatchVis"), EGPD_Input), TEXT("false"));
			Ctx.Connect(BrHasShowcase->GetElsePin(), Ctx.Pin(SetWatchVisFalse, UEdGraphSchema_K2::PN_Execute));
		}

		// 4. Add then_6 (PawnScanBudget), then_7 (dynamic EnforceVisibleTrackedMods), then_8 (bLastPawnHidden edge), then_9 (Story-only 0.8s rescan)
		Seq->AddInputPin();
		Seq->AddInputPin();
		Seq->AddInputPin();
		Seq->AddInputPin();

		// then_6: PawnScanBudget > 0 && IsValid(TmpCurPawn) && (Now - LastPawnScanTime >= 0.25 || Now < LastPawnScanTime)
		{
			auto* GetPB = Ctx.MakeSelfVarGet(G, HubBP, TEXT("PawnScanBudget"), FVector2D(480, 1020));
			auto* Gt0 = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Greater_IntInt"), FVector2D(680, 1020));
			Ctx.Connect(Ctx.Pin(GetPB, TEXT("PawnScanBudget"), EGPD_Output), Ctx.Pin(Gt0, TEXT("A")));
			Ctx.SetDef(Ctx.Pin(Gt0, TEXT("B")), TEXT("0"));

			auto* IsValidP = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(680, 1100));
			Ctx.Connect(Ctx.Pin(GetTmpPawn, TEXT("TmpCurPawn"), EGPD_Output), Ctx.Pin(IsValidP, TEXT("Object")));

			auto* AndRunPB = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(880, 1040));
			Ctx.Connect(Ctx.Pin(Gt0, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndRunPB, TEXT("A")));
			Ctx.Connect(Ctx.Pin(IsValidP, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndRunPB, TEXT("B")));

			auto* BrRunPB = Ctx.MakeBranch(G, FVector2D(1080, 1000));
			Ctx.Connect(Seq->GetThenPinGivenIndex(6), Ctx.Pin(BrRunPB, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(AndRunPB, UEdGraphSchema_K2::PN_ReturnValue), BrRunPB->GetConditionPin());

			auto* NowT = Ctx.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetRealTimeSeconds"), FVector2D(1080, 1180));
			auto* LastT = Ctx.MakeSelfVarGet(G, HubBP, TEXT("LastPawnScanTime"), FVector2D(1080, 1280));
			auto* DiffT = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Subtract_DoubleDouble"), FVector2D(1320, 1180));
			auto* Ge025 = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("GreaterEqual_DoubleDouble"), FVector2D(1520, 1180));
			auto* LtLast = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Less_DoubleDouble"), FVector2D(1520, 1280));
			auto* OrTime = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 2, FVector2D(1720, 1220));
			Ctx.Connect(Ctx.Pin(NowT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(DiffT, TEXT("A")));
			Ctx.Connect(Ctx.Pin(LastT, TEXT("LastPawnScanTime"), EGPD_Output), Ctx.Pin(DiffT, TEXT("B")));
			Ctx.Connect(Ctx.Pin(DiffT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(Ge025, TEXT("A")));
			Ctx.SetDef(Ctx.Pin(Ge025, TEXT("B")), TEXT("0.25"));
			Ctx.Connect(Ctx.Pin(NowT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(LtLast, TEXT("A")));
			Ctx.Connect(Ctx.Pin(LastT, TEXT("LastPawnScanTime"), EGPD_Output), Ctx.Pin(LtLast, TEXT("B")));
			Ctx.Connect(Ctx.Pin(Ge025, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrTime, TEXT("A")));
			Ctx.Connect(Ctx.Pin(LtLast, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrTime, TEXT("B")));

			auto* BrTime = Ctx.MakeBranch(G, FVector2D(1880, 1000));
			Ctx.Connect(BrRunPB->GetThenPin(), Ctx.Pin(BrTime, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(OrTime, UEdGraphSchema_K2::PN_ReturnValue), BrTime->GetConditionPin());

			auto* SetLT = Ctx.MakeSelfVarSet(G, HubBP, TEXT("LastPawnScanTime"), FVector2D(2120, 1000));
			Ctx.Connect(BrTime->GetThenPin(), Ctx.Pin(SetLT, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(NowT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(SetLT, TEXT("LastPawnScanTime"), EGPD_Input));

			auto* DecPB = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Subtract_IntInt"), FVector2D(2120, 1140));
			Ctx.Connect(Ctx.Pin(GetPB, TEXT("PawnScanBudget"), EGPD_Output), Ctx.Pin(DecPB, TEXT("A")));
			Ctx.SetDef(Ctx.Pin(DecPB, TEXT("B")), TEXT("1"));

			auto* SetPB = Ctx.MakeSelfVarSet(G, HubBP, TEXT("PawnScanBudget"), FVector2D(2380, 1000));
			Ctx.Connect(Ctx.Pin(SetLT, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetPB, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(DecPB, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(SetPB, TEXT("PawnScanBudget"), EGPD_Input));

			auto* ScanP = Ctx.MakeSelfCall(G, HubBP, TEXT("ProcessSingleActorForMods"), FVector2D(2640, 1000));
			Ctx.Connect(Ctx.Pin(SetPB, UEdGraphSchema_K2::PN_Then), Ctx.Pin(ScanP, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(GetTmpPawn, TEXT("TmpCurPawn"), EGPD_Output), Ctx.Pin(ScanP, TEXT("TargetActor")));
		}

		// then_7: TrackedMeshes.Length > 0 && (Now - LastShowcaseEnforceTime >= (bStoryWatchVis ? 0.08 : 0.25) || Now < LastShowcaseEnforceTime) -> EnforceVisibleTrackedMods
		{
			auto* GetTM = Ctx.MakeSelfVarGet(G, HubBP, TEXT("TrackedMeshes"), FVector2D(480, 1460));
			auto* ArrLen = Ctx.MakeArrayCall(G, TEXT("Array_Length"), FVector2D(680, 1460));
			Ctx.Connect(Ctx.Pin(GetTM, TEXT("TrackedMeshes"), EGPD_Output), Ctx.Pin(ArrLen, TEXT("TargetArray")));
			auto* Gt0 = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Greater_IntInt"), FVector2D(880, 1460));
			Ctx.Connect(Ctx.Pin(ArrLen, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(Gt0, TEXT("A")));
			Ctx.SetDef(Ctx.Pin(Gt0, TEXT("B")), TEXT("0"));

			auto* BrHasTracked = Ctx.MakeBranch(G, FVector2D(1080, 1420));
			Ctx.Connect(Seq->GetThenPinGivenIndex(7), Ctx.Pin(BrHasTracked, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(Gt0, UEdGraphSchema_K2::PN_ReturnValue), BrHasTracked->GetConditionPin());

			auto* GetStoryVis = Ctx.MakeSelfVarGet(G, HubBP, TEXT("bStoryWatchVis"), FVector2D(1080, 1780));
			auto* SelInterval = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("SelectFloat"), FVector2D(1300, 1780));
			Ctx.SetDef(Ctx.Pin(SelInterval, TEXT("A")), TEXT("0.08"));
			Ctx.SetDef(Ctx.Pin(SelInterval, TEXT("B")), TEXT("0.25"));
			Ctx.Connect(Ctx.Pin(GetStoryVis, TEXT("bStoryWatchVis"), EGPD_Output), Ctx.Pin(SelInterval, TEXT("bPickA")));

			auto* NowT = Ctx.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetRealTimeSeconds"), FVector2D(1080, 1580));
			auto* LastT = Ctx.MakeSelfVarGet(G, HubBP, TEXT("LastShowcaseEnforceTime"), FVector2D(1080, 1680));
			auto* DiffT = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Subtract_DoubleDouble"), FVector2D(1320, 1580));
			auto* GeInt = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("GreaterEqual_DoubleDouble"), FVector2D(1560, 1580));
			auto* LtLast = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Less_DoubleDouble"), FVector2D(1560, 1680));
			auto* OrTime = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 2, FVector2D(1760, 1620));
			Ctx.Connect(Ctx.Pin(NowT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(DiffT, TEXT("A")));
			Ctx.Connect(Ctx.Pin(LastT, TEXT("LastShowcaseEnforceTime"), EGPD_Output), Ctx.Pin(DiffT, TEXT("B")));
			Ctx.Connect(Ctx.Pin(DiffT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(GeInt, TEXT("A")));
			Ctx.Connect(Ctx.Pin(SelInterval, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(GeInt, TEXT("B")));
			Ctx.Connect(Ctx.Pin(NowT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(LtLast, TEXT("A")));
			Ctx.Connect(Ctx.Pin(LastT, TEXT("LastShowcaseEnforceTime"), EGPD_Output), Ctx.Pin(LtLast, TEXT("B")));
			Ctx.Connect(Ctx.Pin(GeInt, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrTime, TEXT("A")));
			Ctx.Connect(Ctx.Pin(LtLast, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrTime, TEXT("B")));

			auto* BrEnfTime = Ctx.MakeBranch(G, FVector2D(1920, 1420));
			Ctx.Connect(BrHasTracked->GetThenPin(), Ctx.Pin(BrEnfTime, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(OrTime, UEdGraphSchema_K2::PN_ReturnValue), BrEnfTime->GetConditionPin());

			auto* SetET = Ctx.MakeSelfVarSet(G, HubBP, TEXT("LastShowcaseEnforceTime"), FVector2D(2160, 1420));
			Ctx.Connect(BrEnfTime->GetThenPin(), Ctx.Pin(SetET, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(NowT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(SetET, TEXT("LastShowcaseEnforceTime"), EGPD_Input));

			auto* EnfAllVis = Ctx.MakeSelfCall(G, HubBP, TEXT("EnforceVisibleTrackedMods"), FVector2D(2440, 1420));
			Ctx.Connect(Ctx.Pin(SetET, UEdGraphSchema_K2::PN_Then), Ctx.Pin(EnfAllVis, UEdGraphSchema_K2::PN_Execute));
		}

		// then_8: bLastPawnHidden edge detection (0 overhead unless CurPawn->bHidden flips true<->false)
		{
			auto* IsValidP = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(480, 1980));
			Ctx.Connect(Ctx.Pin(GetTmpPawn, TEXT("TmpCurPawn"), EGPD_Output), Ctx.Pin(IsValidP, TEXT("Object")));
			auto* BrValidP = Ctx.MakeBranch(G, FVector2D(700, 1960));
			Ctx.Connect(Seq->GetThenPinGivenIndex(8), Ctx.Pin(BrValidP, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(IsValidP, UEdGraphSchema_K2::PN_ReturnValue), BrValidP->GetConditionPin());

			auto* GetPHid = Ctx.MakeExternalVarGet(G, AActor::StaticClass(), TEXT("bHidden"), FVector2D(700, 2100));
			Ctx.Connect(Ctx.Pin(GetTmpPawn, TEXT("TmpCurPawn"), EGPD_Output), Ctx.Pin(GetPHid, UEdGraphSchema_K2::PN_Self));
			auto* GetLastPHid = Ctx.MakeSelfVarGet(G, HubBP, TEXT("bLastPawnHidden"), FVector2D(700, 2180));
			auto* NeqHid = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("NotEqual_BoolBool"), FVector2D(940, 2120));
			Ctx.Connect(Ctx.Pin(GetPHid, TEXT("bHidden"), EGPD_Output), Ctx.Pin(NeqHid, TEXT("A")));
			Ctx.Connect(Ctx.Pin(GetLastPHid, TEXT("bLastPawnHidden"), EGPD_Output), Ctx.Pin(NeqHid, TEXT("B")));

			auto* BrHidChanged = Ctx.MakeBranch(G, FVector2D(1120, 1960));
			Ctx.Connect(BrValidP->GetThenPin(), Ctx.Pin(BrHidChanged, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(NeqHid, UEdGraphSchema_K2::PN_ReturnValue), BrHidChanged->GetConditionPin());

			auto* SetLastHid = Ctx.MakeSelfVarSet(G, HubBP, TEXT("bLastPawnHidden"), FVector2D(1360, 1960));
			Ctx.Connect(BrHidChanged->GetThenPin(), Ctx.Pin(SetLastHid, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(GetPHid, TEXT("bHidden"), EGPD_Output), Ctx.Pin(SetLastHid, TEXT("bLastPawnHidden"), EGPD_Input));

			auto* NotCurHid = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Not_PreBool"), FVector2D(1360, 2120));
			Ctx.Connect(Ctx.Pin(GetPHid, TEXT("bHidden"), EGPD_Output), Ctx.Pin(NotCurHid, TEXT("A")));

			auto* BrUnhidden = Ctx.MakeBranch(G, FVector2D(1600, 1960));
			Ctx.Connect(Ctx.Pin(SetLastHid, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BrUnhidden, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(NotCurHid, UEdGraphSchema_K2::PN_ReturnValue), BrUnhidden->GetConditionPin());

			// Then (just unhidden -> back from UI / Story): rescan CurPawn & ForceApplyAllModStates & schedule 4 pawn scans
			auto* ScanPNow = Ctx.MakeSelfCall(G, HubBP, TEXT("ProcessSingleActorForMods"), FVector2D(1880, 1900));
			Ctx.Connect(BrUnhidden->GetThenPin(), Ctx.Pin(ScanPNow, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(GetTmpPawn, TEXT("TmpCurPawn"), EGPD_Output), Ctx.Pin(ScanPNow, TEXT("TargetActor")));

			auto* ForceAllNow = Ctx.MakeSelfCall(G, HubBP, TEXT("ForceApplyAllModStates"), FVector2D(2180, 1900));
			Ctx.Connect(Ctx.Pin(ScanPNow, UEdGraphSchema_K2::PN_Then), Ctx.Pin(ForceAllNow, UEdGraphSchema_K2::PN_Execute));

			auto* SetEdgePB = Ctx.MakeSelfVarSet(G, HubBP, TEXT("PawnScanBudget"), FVector2D(2440, 1900));
			Ctx.SetDef(Ctx.Pin(SetEdgePB, TEXT("PawnScanBudget"), EGPD_Input), TEXT("4"));
			auto* SetEdgePT = Ctx.MakeSelfVarSet(G, HubBP, TEXT("LastPawnScanTime"), FVector2D(2680, 1900));
			Ctx.SetDef(Ctx.Pin(SetEdgePT, TEXT("LastPawnScanTime"), EGPD_Input), TEXT("-10.0"));
			Ctx.Connect(Ctx.Pin(ForceAllNow, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetEdgePB, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(SetEdgePB, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetEdgePT, UEdGraphSchema_K2::PN_Execute));

			// Else (just hidden -> Plot/Cutscene/UI started): bump probe budget & RefreshShowcaseActors immediately!
			auto* SetHideBudget = Ctx.MakeSelfVarSet(G, HubBP, TEXT("ShowcaseProbeBudget"), FVector2D(1880, 2120));
			Ctx.SetDef(Ctx.Pin(SetHideBudget, TEXT("ShowcaseProbeBudget"), EGPD_Input), TEXT("8"));
			auto* RefStoryNow = Ctx.MakeSelfCall(G, HubBP, TEXT("RefreshShowcaseActors"), FVector2D(2160, 2120));
			Ctx.Connect(BrUnhidden->GetElsePin(), Ctx.Pin(SetHideBudget, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(SetHideBudget, UEdGraphSchema_K2::PN_Then), Ctx.Pin(RefStoryNow, UEdGraphSchema_K2::PN_Execute));
		}

		// then_9: Story-only 0.8s supplemental RefreshShowcaseActors
		// Active ONLY when (IsValid(TmpCurVT) && TmpCurVT != TmpCurPawn) || (IsValid(TmpCurPawn) && TmpCurPawn->bHidden) || bStoryWatchVis
		// Zero calls during normal Open World exploration & combat!
		{
			auto* IsValidVT = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(480, 2400));
			Ctx.Connect(Ctx.Pin(GetTmpVT, TEXT("TmpCurVT"), EGPD_Output), Ctx.Pin(IsValidVT, TEXT("Object")));
			auto* NeqVT = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("NotEqual_ObjectObject"), FVector2D(480, 2480));
			Ctx.Connect(Ctx.Pin(GetTmpVT, TEXT("TmpCurVT"), EGPD_Output), Ctx.Pin(NeqVT, TEXT("A")));
			Ctx.Connect(Ctx.Pin(GetTmpPawn, TEXT("TmpCurPawn"), EGPD_Output), Ctx.Pin(NeqVT, TEXT("B")));
			auto* AndVTCut = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(700, 2420));
			Ctx.Connect(Ctx.Pin(IsValidVT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndVTCut, TEXT("A")));
			Ctx.Connect(Ctx.Pin(NeqVT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndVTCut, TEXT("B")));

			auto* IsValidP = Ctx.MakeCall(G, UKismetSystemLibrary::StaticClass(), TEXT("IsValid"), FVector2D(480, 2580));
			Ctx.Connect(Ctx.Pin(GetTmpPawn, TEXT("TmpCurPawn"), EGPD_Output), Ctx.Pin(IsValidP, TEXT("Object")));
			auto* GetPHid = Ctx.MakeExternalVarGet(G, AActor::StaticClass(), TEXT("bHidden"), FVector2D(480, 2660));
			Ctx.Connect(Ctx.Pin(GetTmpPawn, TEXT("TmpCurPawn"), EGPD_Output), Ctx.Pin(GetPHid, UEdGraphSchema_K2::PN_Self));
			auto* AndPHid = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(700, 2600));
			Ctx.Connect(Ctx.Pin(IsValidP, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndPHid, TEXT("A")));
			Ctx.Connect(Ctx.Pin(GetPHid, TEXT("bHidden"), EGPD_Output), Ctx.Pin(AndPHid, TEXT("B")));

			auto* GetStoryVis = Ctx.MakeSelfVarGet(G, HubBP, TEXT("bStoryWatchVis"), FVector2D(700, 2720));

			auto* OrStoryMode = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 3, FVector2D(920, 2520));
			Ctx.Connect(Ctx.Pin(AndVTCut, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrStoryMode, TEXT("A")));
			Ctx.Connect(Ctx.Pin(AndPHid, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrStoryMode, TEXT("B")));
			Ctx.Connect(Ctx.Pin(GetStoryVis, TEXT("bStoryWatchVis"), EGPD_Output), Ctx.Pin(OrStoryMode, TEXT("C")));

			auto* BrInStory = Ctx.MakeBranch(G, FVector2D(1120, 2380));
			Ctx.Connect(Seq->GetThenPinGivenIndex(9), Ctx.Pin(BrInStory, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(OrStoryMode, UEdGraphSchema_K2::PN_ReturnValue), BrInStory->GetConditionPin());

			auto* NowT = Ctx.MakeCall(G, UGameplayStatics::StaticClass(), TEXT("GetRealTimeSeconds"), FVector2D(1120, 2560));
			auto* LastT = Ctx.MakeSelfVarGet(G, HubBP, TEXT("LastStoryRescanTime"), FVector2D(1120, 2660));
			auto* DiffT = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Subtract_DoubleDouble"), FVector2D(1360, 2560));
			auto* Ge08 = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("GreaterEqual_DoubleDouble"), FVector2D(1560, 2560));
			auto* LtLast = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Less_DoubleDouble"), FVector2D(1560, 2660));
			auto* OrTime = Ctx.MakeBoolOp(G, TEXT("BooleanOR"), 2, FVector2D(1760, 2600));
			Ctx.Connect(Ctx.Pin(NowT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(DiffT, TEXT("A")));
			Ctx.Connect(Ctx.Pin(LastT, TEXT("LastStoryRescanTime"), EGPD_Output), Ctx.Pin(DiffT, TEXT("B")));
			Ctx.Connect(Ctx.Pin(DiffT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(Ge08, TEXT("A")));
			Ctx.SetDef(Ctx.Pin(Ge08, TEXT("B")), TEXT("0.8"));
			Ctx.Connect(Ctx.Pin(NowT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(LtLast, TEXT("A")));
			Ctx.Connect(Ctx.Pin(LastT, TEXT("LastStoryRescanTime"), EGPD_Output), Ctx.Pin(LtLast, TEXT("B")));
			Ctx.Connect(Ctx.Pin(Ge08, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrTime, TEXT("A")));
			Ctx.Connect(Ctx.Pin(LtLast, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(OrTime, TEXT("B")));

			auto* BrTime = Ctx.MakeBranch(G, FVector2D(1920, 2380));
			Ctx.Connect(BrInStory->GetThenPin(), Ctx.Pin(BrTime, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(OrTime, UEdGraphSchema_K2::PN_ReturnValue), BrTime->GetConditionPin());

			auto* SetST = Ctx.MakeSelfVarSet(G, HubBP, TEXT("LastStoryRescanTime"), FVector2D(2160, 2380));
			Ctx.Connect(BrTime->GetThenPin(), Ctx.Pin(SetST, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(NowT, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(SetST, TEXT("LastStoryRescanTime"), EGPD_Input));

			auto* RefStory = Ctx.MakeSelfCall(G, HubBP, TEXT("RefreshShowcaseActors"), FVector2D(2440, 2380));
			Ctx.Connect(Ctx.Pin(SetST, UEdGraphSchema_K2::PN_Then), Ctx.Pin(RefStory, UEdGraphSchema_K2::PN_Execute));
		}

		return !Ctx.bFailed;
	}

	static bool PatchHasRenderedPresentalRole(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("HasRenderedPresentalRole"));
		if (!G) return false;

		auto* WasRendered = Ctx.GetCallNodeAt(G, 18, TEXT("WasRecentlyRendered"));
		if (Ctx.bFailed) return false;

		// V4: Keep HasRenderedPresentalRole strictly scoped to true UI SPPresentalRole actors (V2 behavior).
		// Do NOT match generic SequencerActor tags here, so Story cutscenes & Dialogue choices never lock the cursor or hide Plot actors.
		Ctx.SetDef(Ctx.Pin(WasRendered, TEXT("Tolerance")), TEXT("0.6"));
		return !Ctx.bFailed;
	}

	static bool PatchCollectTrackedModsByFilter(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("CollectTrackedModsByFilter"));
		if (!G) return false;

		auto* GetOwner = Ctx.GetCallNodeAt(G, 8, TEXT("GetOwner"));
		auto* WasRendered = Ctx.GetCallNodeAt(G, 17, TEXT("WasRecentlyRendered"));
		auto* BrRendered = Ctx.GetNodeAt<UK2Node_IfThenElse>(G, 19, TEXT("BrRendered"));
		auto* EqOwnerPawn = Ctx.GetCallNodeAt(G, 30, TEXT("EqualEqual_ObjectObject"));
		auto* AndMode0 = Ctx.GetCallNodeAt(G, 32, TEXT("BooleanAND"));
		auto* BrInclude = Ctx.GetNodeAt<UK2Node_IfThenElse>(G, 38, TEXT("BrInclude"));
		if (Ctx.bFailed) return false;

		Ctx.SetDef(Ctx.Pin(WasRendered, TEXT("Tolerance")), TEXT("0.6"));

		// Splice IsShowcaseActor(Owner, bIncludeUntaggedSkeletal=true) between BrRendered.then and BrInclude.execute
		BrRendered->GetThenPin()->BreakAllPinLinks();
		Ctx.Pin(AndMode0, TEXT("B"))->BreakAllPinLinks();

		auto* IsScCall = Ctx.MakeSelfCall(G, HubBP, TEXT("IsShowcaseActor"), FVector2D(2900, 0));
		Ctx.Connect(BrRendered->GetThenPin(), Ctx.Pin(IsScCall, UEdGraphSchema_K2::PN_Execute));
		Ctx.Connect(Ctx.Pin(GetOwner, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(IsScCall, TEXT("TargetActor")));
		Ctx.SetDef(Ctx.Pin(IsScCall, TEXT("bIncludeUntaggedSkeletal")), TEXT("true"));
		Ctx.Connect(Ctx.Pin(IsScCall, UEdGraphSchema_K2::PN_Then), Ctx.Pin(BrInclude, UEdGraphSchema_K2::PN_Execute));

		auto* NotPawn = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("Not_PreBool"), FVector2D(2900, 780));
		Ctx.Connect(Ctx.Pin(EqOwnerPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(NotPawn, TEXT("A")));
		auto* AndScNotPawn = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(3120, 480));
		Ctx.Connect(Ctx.Pin(IsScCall, TEXT("bIsShowcase")), Ctx.Pin(AndScNotPawn, TEXT("A")));
		Ctx.Connect(Ctx.Pin(NotPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndScNotPawn, TEXT("B")));
		Ctx.Connect(Ctx.Pin(AndScNotPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndMode0, TEXT("B")));

		return !Ctx.bFailed;
	}

	static bool PatchFindVisibleInSceneMods(FBPFixContext& Ctx, UWidgetBlueprint* HubBP)
	{
		UEdGraph* G = Ctx.FindGraphChecked(HubBP, TEXT("FindVisibleInSceneMods"));
		if (!G) return false;

		auto* RetNode = Ctx.GetNodeAt<UK2Node_FunctionResult>(G, 1, TEXT("Result"));
		auto* GetPlayerPawn = Ctx.GetCallNodeAt(G, 2, TEXT("GetPlayerPawn"));
		auto* GetShowCursor = Ctx.GetVarNodeAt(G, 3, TEXT("bShowMouseCursor"));
		auto* GetInCharUI = Ctx.GetVarNodeAt(G, 7, TEXT("bInCharUI"));
		auto* NotInCharUI = Ctx.GetCallNodeAt(G, 8, TEXT("Not_PreBool"));
		auto* Seq = Ctx.GetNodeAt<UK2Node_ExecutionSequence>(G, 11, TEXT("FilterSeq"));
		auto* TemplateGetOutMods = Ctx.GetVarNodeAt(G, 12, TEXT("OutMods"));
		auto* TemplateSetOutMods = Ctx.GetVarNodeAt(G, 18, TEXT("OutMods"));
		auto* AndFallbackPawn = Ctx.GetCallNodeAt(G, 36, TEXT("BooleanAND"));
		if (Ctx.bFailed) return false;

		// 1. Remove !bShowMouseCursor restriction from then_3 CurPawn fallback so Alt + Hotkey / cursor-up works in Open World
		Ctx.Pin(AndFallbackPawn, TEXT("B"))->BreakAllPinLinks();
		Ctx.Connect(Ctx.Pin(NotInCharUI, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndFallbackPawn, TEXT("B")));

		// 2. Shift ReturnNode from then_4 -> then_6, adding two safety fallbacks:
		//    then_4: (!bInCharUI && bShowMouseCursor) && OutMods.Length == 0 -> Mode=0, ReqRendered=false (unrendered Squad/UI fallback)
		//    then_5: (bInCharUI) && OutMods.Length == 0 -> Mode=2, ReqRendered=true (scene fallback inside showcase UI)
		Seq->GetThenPinGivenIndex(4)->BreakAllPinLinks();
		Seq->AddInputPin();
		Seq->AddInputPin();

		auto BuildEmptyFallback = [&](int32 SeqIdx, int32 Mode, bool bReqRend, UEdGraphPin* ModeGatePin, float Y)
		{
			auto* GetOM = Ctx.MakeClonedVarGet(G, TemplateGetOutMods, FVector2D(1180, Y));
			auto* ArrLen = Ctx.MakeArrayCall(G, TEXT("Array_Length"), FVector2D(1380, Y));
			auto* Eq0 = Ctx.MakeCall(G, UKismetMathLibrary::StaticClass(), TEXT("EqualEqual_IntInt"), FVector2D(1580, Y));
			auto* AndCond = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(1780, Y));
			auto* BrCond = Ctx.MakeBranch(G, FVector2D(1980, Y - 60));
			auto* CollectCall = Ctx.MakeSelfCall(G, HubBP, TEXT("CollectTrackedModsByFilter"), FVector2D(2240, Y - 60));
			auto* SetOM = Ctx.MakeClonedVarSet(G, TemplateSetOutMods, FVector2D(2620, Y - 60));

			Ctx.Connect(Ctx.Pin(GetOM, TEXT("OutMods"), EGPD_Output), Ctx.Pin(ArrLen, TEXT("TargetArray")));
			Ctx.Connect(Ctx.Pin(ArrLen, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(Eq0, TEXT("A")));
			Ctx.SetDef(Ctx.Pin(Eq0, TEXT("B")), TEXT("0"));
			Ctx.Connect(Ctx.Pin(Eq0, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndCond, TEXT("A")));
			Ctx.Connect(ModeGatePin, Ctx.Pin(AndCond, TEXT("B")));
			Ctx.Connect(Seq->GetThenPinGivenIndex(SeqIdx), Ctx.Pin(BrCond, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(AndCond, UEdGraphSchema_K2::PN_ReturnValue), BrCond->GetConditionPin());

			Ctx.Connect(BrCond->GetThenPin(), Ctx.Pin(CollectCall, UEdGraphSchema_K2::PN_Execute));
			Ctx.SetDef(Ctx.Pin(CollectCall, TEXT("FilterMode")), FString::FromInt(Mode));
			Ctx.Connect(Ctx.Pin(GetPlayerPawn, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(CollectCall, TEXT("CurPawn")));
			Ctx.SetDef(Ctx.Pin(CollectCall, TEXT("bRequireRendered")), bReqRend ? TEXT("true") : TEXT("false"));

			Ctx.Connect(Ctx.Pin(CollectCall, UEdGraphSchema_K2::PN_Then), Ctx.Pin(SetOM, UEdGraphSchema_K2::PN_Execute));
			Ctx.Connect(Ctx.Pin(CollectCall, TEXT("FoundModIndices")), Ctx.Pin(SetOM, TEXT("OutMods"), EGPD_Input));
		};

		auto* AndNotCharButCursor = Ctx.MakeBoolOp(G, TEXT("BooleanAND"), 2, FVector2D(980, 480));
		Ctx.Connect(Ctx.Pin(NotInCharUI, UEdGraphSchema_K2::PN_ReturnValue), Ctx.Pin(AndNotCharButCursor, TEXT("A")));
		Ctx.Connect(Ctx.Pin(GetShowCursor, TEXT("bShowMouseCursor"), EGPD_Output), Ctx.Pin(AndNotCharButCursor, TEXT("B")));

		BuildEmptyFallback(4, 0, false, Ctx.Pin(AndNotCharButCursor, UEdGraphSchema_K2::PN_ReturnValue), 520.f);
		BuildEmptyFallback(5, 2, true, Ctx.Pin(GetInCharUI, TEXT("bInCharUI"), EGPD_Output), 740.f);
		Ctx.Connect(Seq->GetThenPinGivenIndex(6), Ctx.Pin(RetNode, UEdGraphSchema_K2::PN_Execute));

		return !Ctx.bFailed;
	}
} // namespace ModHubFixInternal

UModHubFixCommandlet::UModHubFixCommandlet()
{
	IsClient = false;
	IsEditor = true;
	IsServer = false;
	LogToConsole = true;
}

int32 UModHubFixCommandlet::Main(const FString& Params)
{
	FAssetRegistryModule& AssetRegistryModule =
		FModuleManager::LoadModuleChecked<FAssetRegistryModule>("AssetRegistry");
	AssetRegistryModule.Get().SearchAllAssets(true);

	FString Mode = TEXT("Inspect");
	FParse::Value(*Params, TEXT("Mode="), Mode);

	FString OutPath;
	FParse::Value(*Params, TEXT("Out="), OutPath);

	UAnimBlueprint* BridgeBP = LoadObject<UAnimBlueprint>(nullptr, TEXT("/Game/ModHub/Core/ABP_ModBridge.ABP_ModBridge"));
	UWidgetBlueprint* HubBP = LoadObject<UWidgetBlueprint>(nullptr, TEXT("/Game/ModHub/Core/WBP_ModHub.WBP_ModHub"));
	UBlueprint* BflBP = LoadObject<UBlueprint>(nullptr, TEXT("/Game/ModHub/Core/BFL_ModHub.BFL_ModHub"));

	if (!BridgeBP || !HubBP || !BflBP)
	{
		UE_LOG(LogModHubFix, Error, TEXT("Failed to load core ModHub blueprints: Bridge=%p Hub=%p BFL=%p"), BridgeBP, HubBP, BflBP);
		return 1;
	}

	auto WriteReport = [&](const FString& TargetFile) -> bool
	{
		TArray<FName> BridgeGraphs = { TEXT("EventGraph") };
		TArray<FName> HubGraphs = {
			TEXT("EventGraph"),
			TEXT("RegisterModFromConfig"),
			TEXT("ApplyGroupState"),
			TEXT("CycleGroupState"),
			TEXT("ApplyModStateToSingleMesh"),
			TEXT("DoesMeshMatchMod"),
			TEXT("TrackMeshForMod"),
			TEXT("PruneTrackedMeshes"),
			TEXT("BumpStateRevision"),
			TEXT("CheckAndSyncMeshFromBridge"),
			TEXT("ResolveModIndexForMesh"),
			TEXT("RegisterShowcaseMesh"),
			TEXT("ProcessSingleActorForMods"),
			TEXT("RefreshShowcaseActors"),
			TEXT("WatchShowcaseMeshes"),
			TEXT("SyncForHotkey"),
			TEXT("ProcessSceneEvents"),
			TEXT("PollHotkeysForMod"),
			TEXT("PollActiveTabHotkeys"),
			TEXT("ToggleHubVisibility"),
			TEXT("HasRenderedPresentalRole"),
			TEXT("CollectTrackedModsByFilter"),
			TEXT("FindVisibleInSceneMods"),
			TEXT("FindFocusedModIndex"),
			TEXT("IsShowcaseActor"),
			TEXT("ScanShowcaseActorClass"),
			TEXT("EnforceVisibleTrackedMods")
		};
		FString Report;
		Report += ModHubFixInternal::DumpBlueprintDetails(BridgeBP, BridgeGraphs);
		Report += ModHubFixInternal::DumpBlueprintDetails(HubBP, HubGraphs);
		return FFileHelper::SaveStringToFile(Report, *TargetFile, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
	};

	if (Mode.Equals(TEXT("Inspect"), ESearchCase::IgnoreCase))
	{
		const FString Dest = OutPath.IsEmpty() ? (FPaths::ProjectDir() / TEXT("inspect_out.txt")) : OutPath;
		if (!WriteReport(Dest))
		{
			UE_LOG(LogModHubFix, Error, TEXT("Failed to save inspection report to %s"), *Dest);
			return 2;
		}
		UE_LOG(LogModHubFix, Display, TEXT("Saved inspection report to %s"), *Dest);
		return 0;
	}

	if (Mode.Equals(TEXT("InspectAll"), ESearchCase::IgnoreCase))
	{
		const FString Dest = OutPath.IsEmpty() ? (FPaths::ProjectDir() / TEXT("inspect_all_out.txt")) : OutPath;
		TArray<FName> EmptyGraphs;
		FString Report;
		Report += ModHubFixInternal::DumpBlueprintDetails(BridgeBP, EmptyGraphs);
		Report += ModHubFixInternal::DumpBlueprintDetails(HubBP, EmptyGraphs);
		Report += ModHubFixInternal::DumpBlueprintDetails(BflBP, EmptyGraphs);
		if (UWidgetBlueprint* RowBP = LoadObject<UWidgetBlueprint>(nullptr, TEXT("/Game/ModHub/Core/WBP_ToggleGroupRow.WBP_ToggleGroupRow")))
		{
			Report += ModHubFixInternal::DumpBlueprintDetails(RowBP, EmptyGraphs);
		}
		if (UWidgetBlueprint* TabBtnBP = LoadObject<UWidgetBlueprint>(nullptr, TEXT("/Game/ModHub/Core/WBP_ModTabButton.WBP_ModTabButton")))
		{
			Report += ModHubFixInternal::DumpBlueprintDetails(TabBtnBP, EmptyGraphs);
		}
		if (UWidgetBlueprint* TabCntBP = LoadObject<UWidgetBlueprint>(nullptr, TEXT("/Game/ModHub/Core/WBP_ModTabContent.WBP_ModTabContent")))
		{
			Report += ModHubFixInternal::DumpBlueprintDetails(TabCntBP, EmptyGraphs);
		}
		if (UBlueprint* HubActorBP = LoadObject<UBlueprint>(nullptr, TEXT("/Game/ModHub/Core/BP_ModHubActor.BP_ModHubActor")))
		{
			Report += ModHubFixInternal::DumpBlueprintDetails(HubActorBP, EmptyGraphs);
		}
		if (!FFileHelper::SaveStringToFile(Report, *Dest, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM))
		{
			UE_LOG(LogModHubFix, Error, TEXT("Failed to save full inspection report to %s"), *Dest);
			return 2;
		}
		UE_LOG(LogModHubFix, Display, TEXT("Saved full inspection report to %s"), *Dest);
		return 0;
	}

	if (Mode.Equals(TEXT("Fix"), ESearchCase::IgnoreCase))
	{
		if (HubBP->NewVariables.ContainsByPredicate([](const FBPVariableDescription& V) { return V.VarName == TEXT("PawnScanBudget"); }))
		{
			UE_LOG(LogModHubFix, Error, TEXT("WBP_ModHub appears already patched (PawnScanBudget exists). Restore clean V2 before re-patching."));
			return 3;
		}

		ModHubFixInternal::FBPFixContext Ctx;

		// Patch WBP_ModHub first so ABP_ModBridge compiles against updated WBP_ModHub cleanly
		if (!ModHubFixInternal::CreateHubPhase1Decls(Ctx, HubBP) ||
			!ModHubFixInternal::PopulateIsShowcaseActor(Ctx, HubBP) ||
			!ModHubFixInternal::PopulateScanShowcaseActorClass(Ctx, HubBP) ||
			!ModHubFixInternal::PopulateEnforceVisibleTrackedMods(Ctx, HubBP) ||
			!ModHubFixInternal::PatchHubEventGraph(Ctx, HubBP) ||
			!ModHubFixInternal::PatchRegisterModFromConfig(Ctx, HubBP) ||
			!ModHubFixInternal::PatchProcessSingleActorForMods(Ctx, HubBP) ||
			!ModHubFixInternal::PatchRefreshShowcaseActors(Ctx, HubBP) ||
			!ModHubFixInternal::PatchPruneTrackedMeshes(Ctx, HubBP) ||
			!ModHubFixInternal::PatchSyncForHotkey(Ctx, HubBP) ||
			!ModHubFixInternal::PatchProcessSceneEvents(Ctx, HubBP) ||
			!ModHubFixInternal::PatchHasRenderedPresentalRole(Ctx, HubBP) ||
			!ModHubFixInternal::PatchCollectTrackedModsByFilter(Ctx, HubBP) ||
			!ModHubFixInternal::PatchFindVisibleInSceneMods(Ctx, HubBP) ||
			!Ctx.CompileBlueprintChecked(HubBP))
		{
			return 4;
		}

		if (!ModHubFixInternal::PatchBridgeBlueprint(Ctx, BridgeBP))
		{
			return 5;
		}

		// Re-compile dependent pass-through / library cleanly to guarantee 0 errors across all ModHub Core
		if (!Ctx.CompileBlueprintChecked(HubBP) || !Ctx.CompileBlueprintChecked(BridgeBP))
		{
			return 6;
		}

		if (!Ctx.SaveBP(HubBP) || !Ctx.SaveBP(BridgeBP))
		{
			return 7;
		}

		if (!OutPath.IsEmpty())
		{
			WriteReport(OutPath);
		}
		UE_LOG(LogModHubFix, Display, TEXT("ModHub V4 fix applied, verified (0 errors/warnings), and saved successfully."));
		return 0;
	}

	UE_LOG(LogModHubFix, Error, TEXT("Unknown Mode=%s"), *Mode);
	return 1;
}
