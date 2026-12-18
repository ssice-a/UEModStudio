#pragma once

#include "CoreMinimal.h"
#include "Commandlets/Commandlet.h"
#include "ModHubV7Commandlet.generated.h"

// V7: minimal-risk hot-path patch on top of the proven V5.1 ModHub graphs.
// Uses ONLY engine types (no SP reflection stubs) -> no unchecked native casts possible.
UCLASS()
class UModHubV7Commandlet : public UCommandlet
{
    GENERATED_BODY()
public:
    UModHubV7Commandlet();
    virtual int32 Main(const FString& Params) override;
};
