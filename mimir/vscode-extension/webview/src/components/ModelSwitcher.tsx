import React from "react";
import { modelDisplayName } from "./modelName";
import { Picker } from "./Picker";

interface Props {
  model: string;
  /** What the endpoint serves; the current model is an option even if the probe missed it. */
  served: string[];
  onSwitch: (model: string) => void;
}

/** The model, in the composer's foot: a choice when the endpoint serves several. */
export const ModelSwitcher: React.FC<Props> = ({ model, served, onSwitch }) => {
  if (!model) return null;
  const models = Array.from(new Set([...served, model]));
  if (models.length === 1) {
    return <span className="model-name" title={model}>{modelDisplayName(model)}</span>;
  }
  return (
    <Picker
      className="model-picker"
      ariaLabel="Model"
      value={model}
      options={models.map((name) => ({ value: name, label: modelDisplayName(name), title: name }))}
      onChange={onSwitch}
    />
  );
};
