/** Name and company, required for every new account. */
export function AccountDetailsFields({
  name,
  company,
  onNameChange,
  onCompanyChange,
}: {
  name: string;
  company: string;
  onNameChange: (value: string) => void;
  onCompanyChange: (value: string) => void;
}) {
  return (
    <>
      <div>
        <label className="mb-1 block text-sm font-medium text-stone-700" htmlFor="name">
          Name
        </label>
        <input
          id="name"
          type="text"
          autoComplete="name"
          className="field-input"
          value={name}
          onChange={(event) => onNameChange(event.target.value)}
          required
          maxLength={255}
        />
      </div>

      <div>
        <label className="mb-1 block text-sm font-medium text-stone-700" htmlFor="company">
          Company
        </label>
        <input
          id="company"
          type="text"
          autoComplete="organization"
          className="field-input"
          value={company}
          onChange={(event) => onCompanyChange(event.target.value)}
          required
          maxLength={255}
        />
      </div>
    </>
  );
}
